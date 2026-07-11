"""
tds_to_obj.py — Converts a parsed 3DS scene (from tds_reader.py) into a single
OBJ file, with one named group per 3DS mesh object.

This mirrors kn5_to_obj.py so that both formats funnel through the exact same,
already-tested OBJ path in model_loader._load_obj_with_real_groups(), which
preserves real per-part group names (for the UI's per-part checkboxes) and
extracts UVs for the AO bake.

Coordinate system: 3DS is a Z-up format, but the renderer (and every other
loader in this project) works in the Y-up convention its default AxisConfig
assumes. So here — and ONLY on this 3DS path, leaving all other formats
untouched — we bake a Z-up -> Y-up conversion into the written vertices:

    (x, y, z) -> (x, z, -y)      # rotation of -90 degrees about the X axis

This is a proper rotation (determinant +1, so triangle winding is preserved)
and it maps the model's up axis (+Z) onto the renderer's up axis (+Y) and the
model's forward axis (+Y) onto -Z (the 'front' camera side). Without it, the
orthographic views come out rotated (front<->bottom, top<->front, and the
left/right views rolled 90 degrees) — the exact symptom real 3DS files show.
Tex coords are unaffected (a spatial rotation doesn't touch UV space).
"""

import math
import sys

import tds_reader


def convert(tds_path, obj_path):
    meshes = tds_reader.read_tds(tds_path)
    meshes = [m for m in meshes if m.vertices and m.faces]
    if not meshes:
        raise ValueError("3DS file contains no mesh geometry.")

    # Validate geometry BEFORE writing anything. A corrupt or truncated 3DS
    # can yield non-finite vertex coordinates (a NaN/Inf float32 would sail
    # through OBJ as a literal 'nan'/'inf' token that float() happily parses,
    # poisoning mesh.bounds and blanking every render) or face indices past
    # the object's own vertex count (which would raise a raw IndexError deep
    # inside _load_obj_with_real_groups, outside the caller's try/except).
    # Catch both here and raise ValueError, which load_model turns into a
    # clean ModelLoadError instead of a stack trace.
    for m in meshes:
        n_verts = len(m.vertices)
        for (x, y, z) in m.vertices:
            if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                raise ValueError(
                    f"3DS object '{m.name}' has a non-finite vertex coordinate "
                    f"(NaN or infinity) — the file is corrupt."
                )
        for (a, b, c) in m.faces:
            if not (0 <= a < n_verts and 0 <= b < n_verts and 0 <= c < n_verts):
                raise ValueError(
                    f"3DS object '{m.name}' has a face referencing a vertex "
                    f"that doesn't exist (index out of range) — the file is "
                    f"corrupt or truncated."
                )

    # UVs are only usable for the AO bake if EVERY object has one UV per
    # vertex — OBJ 'vt' indices are global across the file, so a single
    # object missing UVs would desync every following object's vt index from
    # its v index. UVs are optional for line-art rendering, so if the set is
    # inconsistent we drop them entirely rather than emit a corrupt mapping.
    global_has_uv = all(len(m.uvs) == len(m.vertices) for m in meshes)

    # 3DS object names are short and can repeat; keep parts distinct in the UI
    # by suffixing duplicates (_1, _2, ...), same spirit as _load_with_parts.
    # We probe against every name already emitted (not just a per-base
    # counter), so a suffixed name can't collide with a real object that
    # happens to be named like the suffix — e.g. objects ["A", "A", "A_1"]
    # would otherwise emit two groups both named "A_1" and silently merge
    # their faces into one part.
    used_names = set()

    def unique_name(raw):
        base = raw.strip() or "object"
        name = base
        suffix = 0
        while name in used_names:
            suffix += 1
            name = f"{base}_{suffix}"
        used_names.add(name)
        return name

    with open(obj_path, "w") as out:
        vertex_offset = 0
        for m in meshes:
            out.write(f"g {unique_name(m.name)}\n")

            for (x, y, z) in m.vertices:
                # Z-up (3DS) -> Y-up (renderer): rotate -90 deg about X.
                out.write(f"v {x} {z} {-y}\n")
            if global_has_uv:
                for (u, v) in m.uvs:
                    out.write(f"vt {u} {v}\n")

            for (a, b, c) in m.faces:
                # OBJ indices are 1-based and global across the whole file. We
                # write one UV per vertex, so the global vt index equals the
                # global v index for every corner (valid because every object
                # contributes equal v and vt counts when global_has_uv).
                ia = vertex_offset + a + 1
                ib = vertex_offset + b + 1
                ic = vertex_offset + c + 1
                if global_has_uv:
                    out.write(f"f {ia}/{ia} {ib}/{ib} {ic}/{ic}\n")
                else:
                    out.write(f"f {ia} {ib} {ic}\n")

            vertex_offset += len(m.vertices)

    print(f"Wrote {obj_path}: {len(meshes)} object(s)"
          f"{'' if global_has_uv else ' (no UVs)'}")


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
