"""
tds_reader.py — From-scratch parser for the Autodesk 3D Studio `.3ds` binary
format, extracting each named mesh object's vertices, triangle faces and
(optional) UV coordinates.

Mirrors the approach used for the KN5 format (kn5_reader.py): we parse the
format ourselves rather than pulling in a heavy native dependency (assimp),
keeping the project's dependency list lean. trimesh 4.x has no built-in `.3ds`
loader (confirmed: '3ds' is absent from trimesh.available_formats()), so this
is required for 3DS support.

The 3DS format is a tree of length-prefixed chunks. Each chunk header is:
    uint16  chunk id
    uint32  chunk length   (INCLUDES the 6-byte header)
all little-endian. We only interpret the handful of chunks needed to rebuild
geometry; everything else (materials, lights, cameras, keyframer data, face
smoothing/material sub-groups) is skipped by honoring the declared length.

Chunk ids we care about:
    0x4D4D  MAIN
      0x3D3D  EDIT3DS (mesh editor block)
        0x4000  OBJECT_BLOCK   -> null-terminated name, then sub-chunks
          0x4100  TRIMESH
            0x4110  VERTEX_LIST     uint16 n, then n * 3 float32
            0x4120  FACE_LIST       uint16 n, then n * 4 uint16 (a,b,c,flags)
            0x4140  TEX_COORDS      uint16 n, then n * 2 float32
            0x4160  MESH_MATRIX     local coordinate system (see note below)

Note on coordinates: like most simple 3DS loaders, we use the vertex list as
stored and do NOT apply MESH_MATRIX (0x4160). In practice 3DS files store
vertices already baked into world space, and the mesh matrix describes the
object's local pivot axes; applying it would double-transform. 3DS is a
Z-up, right-handed format — this reader preserves coordinates faithfully (the
exact bytes in the file), and the Z-up -> Y-up conversion the renderer needs
is done one level up in tds_to_obj.py (scoped to the 3DS path only), the same
way kn5_to_obj.py owns KN5's coordinate handling.
"""

import struct
import sys

# Chunk identifiers (little-endian uint16).
_MAIN = 0x4D4D
_EDIT3DS = 0x3D3D
_OBJECT_BLOCK = 0x4000
_TRIMESH = 0x4100
_VERTEX_LIST = 0x4110
_FACE_LIST = 0x4120
_TEX_COORDS = 0x4140

# Chunks whose only job is to hold more sub-chunks: we recurse into them.
_CONTAINER_CHUNKS = (_MAIN, _EDIT3DS, _TRIMESH)


class TdsMesh:
    """One named mesh object parsed out of a 3DS file.

    vertices : list of (x, y, z) float tuples
    faces    : list of (a, b, c) int index tuples (0-based into vertices)
    uvs      : list of (u, v) float tuples, parallel to vertices, or [] if the
               object carried no texture coordinates
    """

    def __init__(self, name):
        self.name = name
        self.vertices = []
        self.faces = []
        self.uvs = []


class TdsParseError(Exception):
    pass


def _read_cstr(data, start, end):
    """Reads a NUL-terminated ASCII string beginning at `start`, not crossing
    `end`. Returns (text, index_just_past_the_NUL)."""
    p = start
    while p < end and data[p] != 0:
        p += 1
    text = data[start:p].decode("latin-1", errors="replace")
    return text, min(p + 1, end)  # +1 to step over the NUL terminator


def _walk(data, start, end, state):
    """Iterates sibling chunks in the byte range [start, end), dispatching the
    ones we understand and skipping the rest by their declared length."""
    p = start
    while p + 6 <= end:
        cid, clen = struct.unpack_from("<HI", data, p)
        # A chunk length shorter than its own header, or one that would run
        # past our parent's bounds, means a malformed/truncated file — stop
        # rather than spin or read out of range.
        if clen < 6:
            break
        cstart = p + 6
        cend = p + clen
        if cend > end:
            cend = end

        if cid in _CONTAINER_CHUNKS:
            _walk(data, cstart, cend, state)

        elif cid == _OBJECT_BLOCK:
            name, after_name = _read_cstr(data, cstart, cend)
            mesh = TdsMesh(name)
            state["current"] = mesh
            _walk(data, after_name, cend, state)
            # An OBJECT_BLOCK can also describe a light or camera (no TRIMESH
            # sub-chunk), which leaves this empty — only keep real geometry.
            if mesh.vertices and mesh.faces:
                state["meshes"].append(mesh)
            state["current"] = None

        elif cid == _VERTEX_LIST:
            cur = state["current"]
            if cur is not None and cstart + 2 <= cend:
                n = struct.unpack_from("<H", data, cstart)[0]
                off = cstart + 2
                verts = []
                for i in range(n):
                    if off + 12 > cend:
                        break
                    x, y, z = struct.unpack_from("<fff", data, off)
                    verts.append((x, y, z))
                    off += 12
                cur.vertices = verts

        elif cid == _FACE_LIST:
            cur = state["current"]
            if cur is not None and cstart + 2 <= cend:
                n = struct.unpack_from("<H", data, cstart)[0]
                off = cstart + 2
                faces = []
                for i in range(n):
                    if off + 8 > cend:
                        break
                    a, b, c, _flags = struct.unpack_from("<HHHH", data, off)
                    faces.append((a, b, c))
                    off += 8
                cur.faces = faces
                # After the face array, FACE_LIST may carry sub-chunks
                # (material groups 0x4130, smoothing groups 0x4150). We don't
                # need them; the outer loop skips to cend via clen.

        elif cid == _TEX_COORDS:
            cur = state["current"]
            if cur is not None and cstart + 2 <= cend:
                n = struct.unpack_from("<H", data, cstart)[0]
                off = cstart + 2
                uvs = []
                for i in range(n):
                    if off + 8 > cend:
                        break
                    u, v = struct.unpack_from("<ff", data, off)
                    uvs.append((u, v))
                    off += 8
                cur.uvs = uvs

        # else: chunk we don't interpret — skip it (handled by advancing p).
        p = cend


def read_tds(path):
    """Parses a `.3ds` file and returns a list of TdsMesh objects (one per
    named mesh with real geometry). Raises TdsParseError if the file isn't a
    recognizable 3DS container."""
    with open(path, "rb") as f:
        data = f.read()

    if len(data) < 6:
        raise TdsParseError("File is too small to be a 3DS file.")

    main_id, main_len = struct.unpack_from("<HI", data, 0)
    if main_id != _MAIN:
        raise TdsParseError(
            f"Not a 3DS file: expected main chunk 0x4D4D, got 0x{main_id:04X}."
        )

    end = min(main_len, len(data)) if main_len >= 6 else len(data)
    state = {"meshes": [], "current": None}
    _walk(data, 6, end, state)
    return state["meshes"]


if __name__ == "__main__":
    for m in read_tds(sys.argv[1]):
        print(f"{m.name}: {len(m.vertices)} verts, {len(m.faces)} faces, "
              f"{len(m.uvs)} uvs")
