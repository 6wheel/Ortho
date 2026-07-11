"""
test_3ds.py — Self-contained smoke test for the .3ds loader path.

Builds a tiny 3DS file in memory (two named unit-cube objects, each with UVs),
hand-encoded straight from the 3DS chunk spec so it's an independent oracle for
tds_reader.py (the test writer shares no code with the reader), then verifies:

  * tds_reader.read_tds()   parses both objects with correct vertex/face counts
  * model_loader.load_model() returns a merged mesh, per-part face ranges keyed
    by the real object names, and a per-vertex UV array

Run:  python test_3ds.py       (exits non-zero on failure)
"""

import os
import struct
import tempfile

import tds_reader
from model_loader import load_model


# --- Minimal 3DS chunk encoder (spec-faithful, independent of the reader) ---

def _chunk(cid, payload):
    return struct.pack("<HI", cid, 6 + len(payload)) + payload


# 8 vertices of a unit cube, 12 triangles, 8 UVs.
_CUBE_VERTS = [
    (0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0),
    (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1),
]
_CUBE_FACES = [
    (0, 1, 2), (0, 2, 3),   # bottom
    (4, 6, 5), (4, 7, 6),   # top
    (0, 4, 5), (0, 5, 1),   # front
    (3, 2, 6), (3, 6, 7),   # back
    (0, 3, 7), (0, 7, 4),   # left
    (1, 5, 6), (1, 6, 2),   # right
]


def _object_chunk(name, offset):
    verts = [(x + offset, y, z) for (x, y, z) in _CUBE_VERTS]

    vlist = struct.pack("<H", len(verts))
    for (x, y, z) in verts:
        vlist += struct.pack("<fff", x, y, z)

    flist = struct.pack("<H", len(_CUBE_FACES))
    for (a, b, c) in _CUBE_FACES:
        flist += struct.pack("<HHHH", a, b, c, 0)

    tlist = struct.pack("<H", len(verts))
    for (x, y, z) in verts:
        tlist += struct.pack("<ff", float(x), float(y))

    trimesh = _chunk(0x4100,
                     _chunk(0x4110, vlist)
                     + _chunk(0x4120, flist)
                     + _chunk(0x4140, tlist))
    return _chunk(0x4000, name.encode("latin-1") + b"\x00" + trimesh)


def _build_3ds():
    edit = _chunk(0x3D3D,
                  _object_chunk("BoxA", 0.0)
                  + _object_chunk("BoxB", 2.0))
    return _chunk(0x4D4D, edit)


def main():
    data = _build_3ds()
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "test.3ds")
        with open(path, "wb") as f:
            f.write(data)

        # 1) Reader parses both objects correctly.
        meshes = tds_reader.read_tds(path)
        assert len(meshes) == 2, f"expected 2 objects, got {len(meshes)}"
        names = [m.name for m in meshes]
        assert names == ["BoxA", "BoxB"], names
        for m in meshes:
            assert len(m.vertices) == 8, (m.name, len(m.vertices))
            assert len(m.faces) == 12, (m.name, len(m.faces))
            assert len(m.uvs) == 8, (m.name, len(m.uvs))

        # 2) Full loader path: merged mesh + named part ranges + UVs.
        mesh, part_ranges, uv = load_model(path)
        assert len(mesh.vertices) == 16, len(mesh.vertices)
        assert len(mesh.faces) == 24, len(mesh.faces)
        assert set(part_ranges) == {"BoxA", "BoxB"}, part_ranges
        assert part_ranges["BoxA"] == (0, 12), part_ranges["BoxA"]
        assert part_ranges["BoxB"] == (12, 24), part_ranges["BoxB"]
        assert uv is not None and uv.shape == (16, 2), None if uv is None else uv.shape

        # 3) Geometry landed in the right place AND the Z-up -> Y-up rotation
        #    (x, y, z) -> (x, z, -y) was applied on the 3DS path. Source cubes
        #    span x,y,z in [0,1] (BoxB offset +2 in x); after the rotation the
        #    merged bounds are x:[0,3], y:[0,1], z:[-1,0].
        lo = mesh.vertices.min(axis=0)
        hi = mesh.vertices.max(axis=0)
        assert abs(lo[0]) < 1e-5 and abs(hi[0] - 3.0) < 1e-5, (lo, hi)   # x unchanged
        assert abs(lo[1]) < 1e-5 and abs(hi[1] - 1.0) < 1e-5, (lo, hi)   # y' = z in [0,1]
        assert abs(lo[2] + 1.0) < 1e-5 and abs(hi[2]) < 1e-5, (lo, hi)   # z' = -y in [-1,0]

    print("test_3ds: OK — 3DS parse + load_model path verified.")


def _mesh_object(name, verts, faces):
    """Builds a bare OBJECT_BLOCK with an arbitrary vertex/face set (no UVs),
    for the corrupt-input robustness cases below."""
    vlist = struct.pack("<H", len(verts))
    for (x, y, z) in verts:
        vlist += struct.pack("<fff", x, y, z)
    flist = struct.pack("<H", len(faces))
    for (a, b, c) in faces:
        flist += struct.pack("<HHHH", a, b, c, 0)
    trimesh = _chunk(0x4100, _chunk(0x4110, vlist) + _chunk(0x4120, flist))
    return _chunk(0x4000, name.encode("latin-1") + b"\x00" + trimesh)


def _scene(objects):
    return _chunk(0x4D4D, _chunk(0x3D3D, b"".join(objects)))


def _write_temp(tmp, data):
    path = os.path.join(tmp, "corrupt.3ds")
    with open(path, "wb") as f:
        f.write(data)
    return path


def robustness():
    """Corrupt/degenerate inputs must surface as a clean ModelLoadError (not a
    raw IndexError/NaN blank render), and duplicate object names must stay
    distinct parts. Guards the code-review fixes #1, #2, #3."""
    # Import here so the happy-path test above still runs even if these change.
    from model_loader import ModelLoadError

    tri = [(0, 1, 2)]
    good = [(0, 0, 0), (1, 0, 0), (1, 1, 0)]

    with tempfile.TemporaryDirectory() as tmp:
        # #1 face index out of range -> ModelLoadError, not IndexError.
        p = _write_temp(tmp, _scene([_mesh_object("Bad", good, [(0, 1, 9)])]))
        try:
            load_model(p)
            raise AssertionError("#1: expected ModelLoadError for OOB face index")
        except ModelLoadError:
            pass

        # #3 non-finite vertex -> ModelLoadError, not a NaN-poisoned mesh.
        nan_verts = [(0, 0, 0), (1, 0, 0), (float("nan"), 1, 0)]
        p = _write_temp(tmp, _scene([_mesh_object("Nan", nan_verts, tri)]))
        try:
            load_model(p)
            raise AssertionError("#3: expected ModelLoadError for NaN vertex")
        except ModelLoadError:
            pass

        # #2 names ['A','A','A_1'] must yield three distinct parts.
        p = _write_temp(tmp, _scene([
            _mesh_object("A", good, tri),
            _mesh_object("A", good, tri),
            _mesh_object("A_1", good, tri),
        ]))
        _, parts, _ = load_model(p)
        assert len(parts) == 3, f"#2: names collapsed: {sorted(parts)}"

    print("test_3ds: OK — corrupt-input + duplicate-name robustness verified.")


if __name__ == "__main__":
    main()
    robustness()
