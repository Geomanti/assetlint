"""assetlint: container, exact kernel, checks, repair, CLI and the performance budget.

The overlap tests are deliberately redundant. Small adversarial cases have their
verdicts written by hand; the generated meshes are graded against an independent
brute-force oracle that always uses rational arithmetic and never the float
filter the kernel uses. A bug in the filter therefore shows up as a disagreement,
not as both sides agreeing on the same mistake.
"""

from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.dont_write_bytecode = True

from assetlint import audit as audit_mod  # noqa: E402
from assetlint import exact, fixtures, glb, islands as islands_mod, mesh, overlap, repair  # noqa: E402
from assetlint import standard as standard_mod  # noqa: E402


def std(name: str = "prop") -> standard_mod.Standard:
    return standard_mod.by_class(name)


def audit_payload(payload: bytes, name: str = "prop"):
    return audit_mod.audit_document(glb.parse_bytes(payload), std(name), f"<case:{name}>")


def findings(audit, code: str):
    return [f for f in audit.findings if f.code == code]


def oracle_area2(triangle_a, triangle_b) -> Fraction:
    """Independent always-rational clipping oracle; no production predicate is called."""
    def orient(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    def point(p):
        return (Fraction(p[0]), Fraction(p[1]))

    a = [point(p) for p in triangle_a]
    b = [point(p) for p in triangle_b]
    sign_a, sign_b = orient(*a), orient(*b)
    if sign_a == 0 or sign_b == 0:
        return Fraction(0)
    if sign_a < 0:
        a = [a[0], a[2], a[1]]
    if sign_b < 0:
        b = [b[0], b[2], b[1]]
    polygon = a
    for i in range(3):
        c, d = b[i], b[(i + 1) % 3]
        if not polygon:
            return Fraction(0)
        out = []
        previous = polygon[-1]
        side_previous = orient(c, d, previous)
        for current in polygon:
            side_current = orient(c, d, current)
            if side_current >= 0:
                if side_previous < 0:
                    denominator = side_previous - side_current
                    out.append(((current[0] * side_previous - previous[0] * side_current) / denominator,
                                (current[1] * side_previous - previous[1] * side_current) / denominator))
                out.append(current)
            elif side_previous >= 0:
                denominator = side_previous - side_current
                out.append(((current[0] * side_previous - previous[0] * side_current) / denominator,
                            (current[1] * side_previous - previous[1] * side_current) / denominator))
            previous, side_previous = current, side_current
        polygon = out
    area = Fraction(0)
    for i, p in enumerate(polygon):
        q = polygon[(i + 1) % len(polygon)]
        area += p[0] * q[1] - q[0] * p[1]
    return abs(area)


def oracle_pairs(triangles) -> tuple[set[tuple[int, int]], int]:
    expected = set()
    comparisons = 0
    for i in range(len(triangles)):
        for j in range(i + 1, len(triangles)):
            comparisons += 1
            if oracle_area2(triangles[i], triangles[j]) > 0:
                expected.add((i, j))
    return expected, comparisons


class TestGlbContainer(unittest.TestCase):
    def test_fixture_parses_and_decodes(self):
        doc = glb.parse_bytes(fixtures.generate("clean"))
        prim = mesh.load(doc).primitives[0]
        self.assertEqual(len(prim.positions), 64)
        self.assertEqual(len(prim.uvs), 64)
        self.assertEqual(len(prim.triangles), 32)
        self.assertEqual(doc.json["asset"]["version"], "2.0")

    def test_chunks_are_four_byte_aligned(self):
        payload = fixtures.generate("clean")
        total = struct.unpack_from("<I", payload, 8)[0]
        self.assertEqual(total, len(payload))
        json_length = struct.unpack_from("<I", payload, 12)[0]
        self.assertEqual(json_length % 4, 0)
        bin_offset = 20 + json_length
        self.assertEqual(payload[bin_offset + 4:bin_offset + 8], b"BIN\x00")

    def test_rejects_bad_magic(self):
        payload = bytearray(fixtures.generate("clean"))
        payload[0:4] = b"glTF"[:3] + b"X"
        with self.assertRaises(glb.GltfError):
            glb.parse_bytes(bytes(payload))

    def test_rejects_wrong_version(self):
        payload = bytearray(fixtures.generate("clean"))
        struct.pack_into("<I", payload, 4, 1)
        with self.assertRaises(glb.GltfError):
            glb.parse_bytes(bytes(payload))

    def test_rejects_truncated_file(self):
        payload = fixtures.generate("clean")
        with self.assertRaises(glb.GltfError):
            glb.parse_bytes(payload[:len(payload) // 2])

    def test_rejects_a_chunk_that_overruns_the_file(self):
        payload = bytearray(fixtures.generate("clean"))
        json_length = struct.unpack_from("<I", payload, 12)[0]
        struct.pack_into("<I", payload, 12, json_length + 4096)
        with self.assertRaises(glb.GltfError):
            glb.parse_bytes(bytes(payload))
    def test_rejects_trailing_bytes(self):
        payload = bytearray(fixtures.generate("clean") + b"\x00")
        struct.pack_into("<I", payload, 8, len(payload))
        with self.assertRaises(glb.GltfError):
            glb.parse_bytes(bytes(payload))

    def test_rejects_a_non_aligned_chunk_length(self):
        payload = bytearray(fixtures.generate("clean"))
        json_length = struct.unpack_from("<I", payload, 12)[0]
        struct.pack_into("<I", payload, 12, json_length - 1)
        with self.assertRaises(glb.GltfError):
            glb.parse_bytes(bytes(payload))

    def test_requires_the_json_chunk_first(self):
        json_data = b'{"asset":{"version":"2.0"}}'
        json_data += b" " * ((4 - len(json_data) % 4) % 4)
        bin_data = b"\x00" * 4
        total = 12 + 8 + len(bin_data) + 8 + len(json_data)
        payload = bytearray(struct.pack("<4sII", b"glTF", 2, total))
        payload.extend(struct.pack("<II", len(bin_data), glb.CHUNK_BIN) + bin_data)
        payload.extend(struct.pack("<II", len(json_data), glb.CHUNK_JSON) + json_data)
        with self.assertRaises(glb.GltfError):
            glb.parse_bytes(bytes(payload))


class TestAccessors(unittest.TestCase):
    def _doc(self, accessor, blob, views=None, extra=None):
        doc = {
            "asset": {"version": "2.0"},
            "accessors": [accessor],
            "bufferViews": views or [{"buffer": 0, "byteOffset": 0, "byteLength": len(blob)}],
            "buffers": [{"byteLength": len(blob)}],
        }
        if extra:
            doc.update(extra)
        return glb.parse_bytes(glb.make_glb(doc, blob))

    def test_interleaved_stride(self):
        # two vertices of (position.xyz, uv.uv) interleaved: stride 20
        values = [1.0, 2.0, 3.0, 0.25, 0.75, 4.0, 5.0, 6.0, 0.5, 0.125]
        blob = struct.pack("<10f", *values)
        doc = glb.Gltf({
            "asset": {"version": "2.0"},
            "accessors": [
                {"bufferView": 0, "byteOffset": 0, "componentType": 5126, "count": 2,
                 "type": "VEC3"},
                {"bufferView": 0, "byteOffset": 12, "componentType": 5126, "count": 2,
                 "type": "VEC2"},
            ],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(blob),
                             "byteStride": 20}],
            "buffers": [{"byteLength": len(blob)}],
        }, blob)
        self.assertEqual(doc.accessor(0).vertex(1), (4.0, 5.0, 6.0))
        self.assertEqual(doc.accessor(1).vertex(0), (0.25, 0.75))

    def test_normalized_unsigned_short_uv(self):
        blob = struct.pack("<4H", 0, 65535, 32768, 16384)
        doc = self._doc({"bufferView": 0, "componentType": 5123, "count": 2, "type": "VEC2",
                         "normalized": True}, blob)
        u, v = doc.accessor(0).vertex(1)
        self.assertAlmostEqual(u, 32768 / 65535, places=9)
        self.assertAlmostEqual(v, 16384 / 65535, places=9)

    def test_normalized_signed_byte_clamps_to_minus_one(self):
        blob = struct.pack("<2b", -128, -1)
        doc = self._doc({"bufferView": 0, "componentType": 5120, "count": 1, "type": "VEC2",
                         "normalized": True}, blob)
        self.assertEqual(doc.accessor(0).vertex(0), (-1.0, -1.0 / 127.0))

    def test_accessor_cannot_read_past_its_buffer_view(self):
        blob = struct.pack("<3f", 1.0, 2.0, 3.0)
        doc = self._doc({"bufferView": 0, "componentType": 5126, "count": 1, "type": "VEC2"},
                        blob, views=[{"buffer": 0, "byteOffset": 0, "byteLength": 4},
                                     {"buffer": 0, "byteOffset": 4, "byteLength": 8}])
        with self.assertRaises(glb.GltfError):
            doc.accessor(0).values()

    def test_mat3_byte_columns_have_four_byte_alignment(self):
        blob = struct.pack("<12b", 1, 4, 7, 99, 2, 5, 8, 99, 3, 6, 9, 99)
        doc = self._doc({"bufferView": 0, "componentType": 5120, "count": 1, "type": "MAT3"}, blob)
        self.assertEqual(doc.accessor(0).values(), [1, 2, 3, 4, 5, 6, 7, 8, 9])

    def test_mat2_byte_omits_final_column_padding(self):
        doc = glb.Gltf({
            "asset": {"version": "2.0"},
            "accessors": [{"bufferView": 0, "componentType": 5121, "count": 1, "type": "MAT2"}],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 6}],
            "buffers": [{"byteLength": 6}],
        }, bytes((1, 2, 99, 99, 3, 4)))
        self.assertEqual(doc.accessor(0).values(), [1, 3, 2, 4])  # row-major API

    def test_sparse_mat3_byte_values_respect_column_padding(self):
        blob = b"\x00" + bytes((1, 2, 3, 99, 4, 5, 6, 99, 7, 8, 9, 0))
        doc = glb.Gltf({
            "asset": {"version": "2.0"},
            "accessors": [{"componentType": 5120, "count": 1, "type": "MAT3",
                           "sparse": {"count": 1,
                                      "indices": {"bufferView": 0, "componentType": 5121},
                                      "values": {"bufferView": 1}}}],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 1},
                            {"buffer": 0, "byteOffset": 1, "byteLength": 12}],
            "buffers": [{"byteLength": len(blob)}],
        }, blob)
        self.assertEqual(doc.accessor(0).values(), [1, 4, 7, 2, 5, 8, 3, 6, 9])  # row-major API

    def test_sparse_values_cannot_read_past_their_buffer_view(self):
        blob = b"\x00" + struct.pack("<2f", 0.25, 0.75)
        doc = glb.Gltf({
            "asset": {"version": "2.0"},
            "accessors": [{"componentType": 5126, "count": 1, "type": "VEC2",
                           "sparse": {"count": 1,
                                      "indices": {"bufferView": 0, "componentType": 5121},
                                      "values": {"bufferView": 1}}}],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 1},
                            {"buffer": 0, "byteOffset": 1, "byteLength": 1}],
            "buffers": [{"byteLength": len(blob)}],
        }, blob)
        with self.assertRaises(glb.GltfError):
            doc.accessor(0).values()

    def test_sparse_accessor_overrides_selected_elements(self):
        base = struct.pack("<9f", *([1.0] * 9))
        sparse_idx = struct.pack("<2H", 0, 2)
        sparse_val = struct.pack("<6f", 9.0, 9.0, 9.0, 7.0, 7.0, 7.0)
        blob = base + sparse_idx + sparse_val
        doc = glb.Gltf({
            "asset": {"version": "2.0"},
            "accessors": [{
                "bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                "sparse": {"count": 2,
                           "indices": {"bufferView": 1, "byteOffset": 0, "componentType": 5123},
                           "values": {"bufferView": 2, "byteOffset": 0}},
            }],
            "bufferViews": [
                {"buffer": 0, "byteOffset": 0, "byteLength": 36},
                {"buffer": 0, "byteOffset": 36, "byteLength": 4},
                {"buffer": 0, "byteOffset": 40, "byteLength": 24},
            ],
            "buffers": [{"byteLength": len(blob)}],
        }, blob)
        values = doc.accessor(0).values()
        self.assertEqual(values, [9.0, 9.0, 9.0, 1.0, 1.0, 1.0, 7.0, 7.0, 7.0])

    def test_accessor_without_buffer_view_is_zero(self):
        doc = glb.Gltf({"asset": {"version": "2.0"},
                        "accessors": [{"componentType": 5126, "count": 3, "type": "SCALAR"}]},
                       b"")
        self.assertEqual(doc.accessor(0).values(), [0.0, 0.0, 0.0])

    def test_missing_external_buffer_names_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "broken.glb"
            path.write_bytes(glb.make_glb({
                "asset": {"version": "2.0"},
                "accessors": [{"bufferView": 0, "componentType": 5126, "count": 1, "type": "VEC3"}],
                "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 12}],
                "buffers": [{"byteLength": 12, "uri": "nowhere.bin"}],
            }, b""))
            doc = glb.parse(path)
            with self.assertRaises(glb.GltfError) as ctx:
                doc.accessor(0).values()
            self.assertIn("nowhere.bin", str(ctx.exception))


class TestExactKernel(unittest.TestCase):
    def test_hand_written_verdicts(self):
        a = ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0))
        halves = ((1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
        inside = ((0.1, 0.1), (0.2, 0.1), (0.1, 0.2))
        vertex_touch = ((1.0, 0.0), (1.0, 1.0), (2.0, 1.0))
        collinear = ((0.0, 0.0), (0.5, 0.5), (1.0, 1.0))
        self.assertTrue(exact.triangles_overlap(a, a))
        self.assertTrue(exact.exact_triangles_overlap(a, a))
        self.assertFalse(exact.triangles_overlap(a, halves))       # shared edge, no area
        self.assertFalse(exact.exact_triangles_overlap(a, halves))
        self.assertTrue(exact.triangles_overlap(a, inside))
        self.assertFalse(exact.triangles_overlap(a, vertex_touch))
        self.assertFalse(exact.triangles_overlap(a, collinear))

    def test_every_winding_combination_has_positive_intersection_area(self):
        ccw = ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0))
        cw = (ccw[0], ccw[2], ccw[1])
        for a in (ccw, cw):
            for b in (ccw, cw):
                with self.subTest(a=a, b=b):
                    self.assertTrue(exact.triangles_overlap(a, b))
                    self.assertTrue(exact.exact_triangles_overlap(a, b))
                    self.assertEqual(exact.exact_overlap_area2(a, b), Fraction(1))

    def test_float_clip_cannot_invent_an_overlap(self):
        a = ((-0.059622735053434364, -54.48413887992669),
             (1432.3012252651577, -11129398.391983923),
             (9855.760848302936, -76579092.27988915))
        b = ((-0.05962273505343438, -54.48413887992672),
             (9855.76084830294, -76579092.27988923),
             (1432.301225265158, -11129398.391983926))
        self.assertEqual(exact.exact_overlap_area2(a, b), 0)
        self.assertFalse(exact.triangles_overlap(a, b))
        self.assertEqual(set(overlap.find_overlaps([a, b])), set())

    def test_overflowing_float_products_cannot_separate_real_overlap(self):
        a = ((0.0, 0.0), (1e308, 5e307), (1e308, 1e308))
        b = ((2e307, 1.5e307), (8e307, 5e307), (8e307, 7e307))
        self.assertFalse(exact.separated_fast(a, b))
        self.assertTrue(exact.triangles_overlap(a, b))
        self.assertEqual(set(overlap.find_overlaps([a, b])), {(0, 1)})

    def test_underflow_does_not_make_a_triangle_degenerate(self):
        triangle = ((0.0, 0.0), (1e-200, 0.0), (0.0, 1e-200))
        self.assertNotEqual(exact.orient_sign(*triangle[0], *triangle[1], *triangle[2]), 0)
        self.assertTrue(exact.triangles_overlap(triangle, triangle))
        hits = overlap.find_overlaps([triangle, triangle])
        self.assertEqual(set(hits), {(0, 1)})
        self.assertGreater(hits[(0, 1)], 0.0)
        self.assertGreater(exact.overlap_area2(triangle, triangle), 0.0)
        self.assertEqual(audit_mod._format_texel_area(1e-4), "1.000e-04")
        self.assertEqual(set(overlap.brute_force_overlaps([triangle, triangle])), {(0, 1)})

    def test_orientation_is_exact_on_a_line(self):
        # three points exactly collinear in floats; the float cross product is 0
        self.assertEqual(exact.orient_sign(0.1, 0.1, 0.2, 0.2, 0.3, 0.3), 0)
        # a point 2^-40 off the line: floats at this magnitude cannot round it away,
        # but the bound must still send it to the rational path rather than guess
        self.assertEqual(exact.orient_sign(0.0, 0.0, 1.0, 1.0, 0.5, 0.5 + 2 ** -40), 1)

    def test_kernel_matches_brute_force_on_fixtures(self):
        for case in ("clean", "overlap", "shared-edge", "touching", "sliver", "t-junction",
                     "degenerate", "mirrored", "density"):
            with self.subTest(case=case):
                doc = glb.parse_bytes(fixtures.generate(case))
                prim = mesh.load(doc).primitives[0]
                triangles = overlap.triangles_of(prim)
                kernel = set(overlap.find_overlaps(triangles))
                reference = set(overlap.brute_force_overlaps(triangles))
                self.assertEqual(kernel, reference)

    def test_kernel_matches_independent_oracle_on_generated_meshes(self):
        import random
        rng = random.Random(20261204)
        pair_count = true_count = 0
        for mesh_index in range(120):
            points = [(rng.randint(0, 64) / 64.0, rng.randint(0, 64) / 64.0)
                      for _ in range(135)]
            triangles = [tuple(points[3 * i:3 * i + 3]) for i in range(45)]
            with self.subTest(mesh=mesh_index):
                kernel = set(overlap.find_overlaps(triangles))
                reference, comparisons = oracle_pairs(triangles)
                pair_count += comparisons
                true_count += len(reference)
                self.assertEqual(kernel, reference)
        self.assertEqual(pair_count, 118800)
        sys.stderr.write(f"\n  [oracle] 120 meshes, {pair_count} pairs, {true_count} true overlaps, "
                         "zero missed/false pairs\n")

    def test_kernel_matches_independent_oracle_at_extreme_scales(self):
        import random
        rng = random.Random(77123)
        pair_count = 0
        for mesh_index in range(36):
            scale = 2.0 ** rng.randint(-80, 80)
            offset = 2.0 ** rng.randint(-20, 20)
            triangles = []
            for _ in range(20):
                triangle = tuple(((rng.randint(-8, 8) / 8.0) * scale + offset,
                                  (rng.randint(-8, 8) / 8.0) * scale - offset)
                                 for _ in range(3))
                if rng.randrange(2):
                    triangle = (triangle[0], triangle[2], triangle[1])
                triangles.append(triangle)
            with self.subTest(mesh=mesh_index, scale=scale, offset=offset):
                reference, comparisons = oracle_pairs(triangles)
                pair_count += comparisons
                self.assertEqual(set(overlap.find_overlaps(triangles)), reference)
        self.assertEqual(pair_count, 6840)
        sys.stderr.write(f"\n  [oracle] 36 extreme-scale meshes, {pair_count} pairs, "
                         "zero missed/false pairs\n")

    def test_large_triangles_are_compared_with_each_other(self):
        large = ((0.0, 0.0), (100.0, 0.0), (0.0, 100.0))
        triangles = [large, large]
        for i in range(10):
            x = 200.0 + 2.0 * i
            triangles.append(((x, 200.0), (x + 1.0, 200.0), (x, 201.0)))
        self.assertEqual(set(overlap.find_overlaps(triangles)), {(0, 1)})
        self.assertEqual(set(overlap.brute_force_overlaps(triangles)), {(0, 1)})

    def test_one_part_in_two_to_the_twenty_overlap_is_found(self):
        big = ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0))
        epsilon = 2 ** -20
        sliver = ((1.0 - epsilon, 0.0), (1.0 + epsilon, 0.0), (0.0, 1.0))
        self.assertTrue(exact.triangles_overlap(big, sliver))
        self.assertTrue(exact.exact_triangles_overlap(big, sliver))

    def test_contact_is_not_overlap_at_many_offsets(self):
        for shift in (2 ** -10, 2 ** -12, 2 ** -16, 0.25):
            with self.subTest(shift=shift):
                left = ((0.0, 0.0), (shift, 0.0), (0.0, shift))
                right = ((shift, 0.0), (shift, shift), (0.0, shift))
                self.assertFalse(exact.triangles_overlap(left, right))
                self.assertFalse(exact.exact_triangles_overlap(left, right))


class TestChecks(unittest.TestCase):
    def test_clean_fixture_passes_every_check(self):
        result = audit_payload(fixtures.generate("clean"))
        self.assertTrue(result.ok, [f.message for f in result.errors])
        self.assertEqual(findings(result, "uv_overlap"), [])

    def test_shared_edge_is_not_an_overlap(self):
        result = audit_payload(fixtures.generate("shared-edge"))
        self.assertEqual(findings(result, "uv_overlap"), [])

    def test_overlap_is_reported_with_texel_area(self):
        result = audit_payload(fixtures.generate("overlap"))
        rows = findings(result, "uv_overlap")
        self.assertEqual(len(rows), 1)
        self.assertGreater(rows[0].data["count"], 0)
        self.assertGreater(rows[0].data["pairs"][0]["area_texels2"], 1.0)

    def test_sliver_overlap_survives_storage_at_float32(self):
        payload = fixtures.generate("sliver")
        prim = mesh.load(glb.parse_bytes(payload)).primitives[0]
        triangles = overlap.triangles_of(prim)
        hits = overlap.find_overlaps(triangles)
        self.assertTrue(hits, "a 1/4096 overlap disappeared after float32 storage")
        self.assertTrue(all(area > 0 for area in hits.values()))

    def test_t_junction_is_found_and_is_not_an_overlap(self):
        result = audit_payload(fixtures.generate("t-junction"))
        tj = findings(result, "t_junction")
        self.assertEqual(len(tj), 1)
        self.assertEqual(tj[0].data["count"], 1)
        self.assertEqual(tj[0].severity, "error")
        self.assertFalse(result.ok)
        self.assertEqual(findings(result, "uv_overlap"), [])

    def test_degenerate_triangle_is_reported_once_not_as_a_t_junction(self):
        result = audit_payload(fixtures.generate("degenerate"))
        self.assertEqual(len(findings(result, "degenerate_triangle")), 1)
        self.assertEqual(findings(result, "t_junction"), [])

    def test_mirrored_island_is_reported(self):
        result = audit_payload(fixtures.generate("mirrored"))
        rows = findings(result, "mirrored_uv")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].data["count"], 1)
        self.assertEqual(rows[0].severity, "error")

    def test_vehicle_standard_allows_mirrored_uvs(self):
        result = audit_mod.audit_document(glb.parse_bytes(fixtures.generate("mirrored")),
                                          std("vehicle"), "<mirror:vehicle>")
        rows = findings(result, "mirrored_uv")
        self.assertEqual(rows[0].severity, "warning")

    def test_density_and_distortion(self):
        result = audit_payload(fixtures.generate("density"))
        rows = findings(result, "texel_density")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].data["count"], 2)
        densities = [row["density"] for row in rows[0].data["sample"]]
        self.assertAlmostEqual(max(densities) / min(densities), 2.0, places=2)

    def test_one_texel_gap_is_a_padding_failure(self):
        payload = fixtures.generate("tight-padding")
        result = audit_payload(payload)
        rows = findings(result, "padding")
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0].data["sample"][0]["gap_px"], 1.0, places=1)
        self.assertEqual(rows[0].data["required_px"], 8.0)

    def test_tile_border_is_a_failure(self):
        result = audit_payload(fixtures.generate("border"))
        rows = findings(result, "border_bleed")
        self.assertEqual(len(rows), 1)
        self.assertLess(rows[0].data["sample"][0]["gap_px"], 2.0)

    def test_touching_islands_have_no_overlap_but_no_padding(self):
        result = audit_payload(fixtures.generate("touching"))
        self.assertEqual(findings(result, "uv_overlap"), [])
        self.assertEqual(len(findings(result, "padding")), 1)

    def test_self_overlap_inside_one_island_is_reported(self):
        result = audit_payload(fixtures.generate("self-overlap"))
        rows = findings(result, "uv_overlap")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].data["pairs"][0]["islands"], [0, 0])
        self.assertFalse(result.ok)

    def test_non_finite_uv_is_an_error_not_a_crash(self):
        result = audit_payload(fixtures.generate("non-finite-uv"))
        self.assertEqual(len(findings(result, "non_finite_uv")), 1)
        self.assertFalse(result.ok)

    def test_partially_skipped_mesh_is_not_clean(self):
        doc = glb.parse_bytes(fixtures.generate("clean"))
        doc.json["meshes"][0]["primitives"].append({
            "attributes": {"POSITION": 0}, "indices": 2, "mode": 4})
        result = audit_mod.audit_document(doc, std(), "<partially-skipped>")
        self.assertEqual(len(findings(result, "primitive_skipped")), 1)
        self.assertFalse(result.ok)

    def test_truncated_padding_scan_cannot_pass_as_clean(self):
        from unittest import mock
        incomplete = audit_mod.padding.PaddingScan([], 0, 400001, True)
        with mock.patch.object(audit_mod.padding, "tight_pairs", return_value=incomplete):
            result = audit_payload(fixtures.generate("clean"))
        self.assertEqual(len(findings(result, "padding_incomplete")), 1)
        self.assertFalse(result.ok)

    def test_islands_split_at_a_uv_seam(self):
        doc = glb.parse_bytes(fixtures.generate("touching"))
        prim = mesh.load(doc).primitives[0]
        self.assertEqual(len(islands_mod.extract(prim)), 2)
        doc = glb.parse_bytes(fixtures.generate("shared-edge"))
        prim = mesh.load(doc).primitives[0]
        self.assertEqual(len(islands_mod.extract(prim)), 1)


class TestRepair(unittest.TestCase):
    def _fix(self, payload: bytes, tmp: Path, name: str = "in.glb"):
        source = tmp / name
        source.write_bytes(payload)
        out = tmp / ("fixed-" + name)
        result = repair.fix_file(source, std(), out_path=out)
        return result, source, out

    def test_fix_removes_overlap_and_reverifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, _source, out = self._fix(fixtures.generate("overlap"), Path(tmp))
            self.assertTrue(result.changed)
            self.assertEqual(result.after["overlap_pairs"], 0)
            check = audit_mod.audit_file(out, std())
            self.assertEqual(findings(check, "uv_overlap"), [])
            self.assertTrue(check.ok, [f.message for f in check.errors])

    def test_fix_normalises_density_to_one_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, _source, out = self._fix(fixtures.generate("density"), Path(tmp))
            self.assertTrue(result.changed)
            check = audit_mod.audit_file(out, std())
            values = [d for pa in check.primitives for d in pa.densities.values()]
            self.assertLess(max(values) / min(values), 1.001)

    def test_fix_normalises_single_island_absolute_density(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, _source, out = self._fix(fixtures.generate("single-density"), Path(tmp))
            self.assertTrue(result.changed)
            check = audit_mod.audit_file(out, std())
            self.assertEqual(findings(check, "texel_density"), [])
            second_out = Path(tmp) / "second.glb"
            second = repair.fix_file(out, std(), out_path=second_out)
            self.assertFalse(second.changed)
            self.assertEqual(out.read_bytes(), second_out.read_bytes())

    def test_all_repairable_fixtures_pass_and_are_byte_idempotent(self):
        for case in ("clean", "overlap", "density", "tight-padding", "border",
                     "single-density", "touching", "sliver"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                result, _source, out = self._fix(fixtures.generate(case), Path(tmp))
                check = audit_mod.audit_file(out, std())
                self.assertTrue(check.ok, [f.message for f in check.errors])
                self.assertEqual(sum(len(pa.island_overlaps) for pa in check.primitives), 0)
                second_out = Path(tmp) / "second.glb"
                second = repair.fix_file(out, std(), out_path=second_out)
                self.assertFalse(second.changed)
                self.assertEqual(out.read_bytes(), second_out.read_bytes())

    def test_fix_replaces_sparse_uvs_without_reapplying_stale_values(self):
        doc = glb.parse_bytes(fixtures.generate("overlap"))
        original = doc.accessor(1).values()
        blob = bytearray(doc.bin_chunk)
        index_offset = len(blob)
        blob.extend(struct.pack("<H", 0) + b"\x00\x00")
        value_offset = len(blob)
        blob.extend(struct.pack("<2f", original[0], original[1]))
        doc.json["bufferViews"].extend([
            {"buffer": 0, "byteOffset": index_offset, "byteLength": 2},
            {"buffer": 0, "byteOffset": value_offset, "byteLength": 8},
        ])
        doc.json["accessors"][1]["sparse"] = {
            "count": 1,
            "indices": {"bufferView": 3, "byteOffset": 0, "componentType": 5123},
            "values": {"bufferView": 4, "byteOffset": 0},
        }
        doc.json["buffers"][0]["byteLength"] = len(blob)
        doc.bin_chunk = bytes(blob)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "sparse.glb"
            source.write_bytes(glb.make_glb(doc.json, doc.bin_chunk))
            out = Path(tmp) / "fixed.glb"
            repair.fix_file(source, std(), out_path=out)
            fixed = glb.parse(out)
            uv_index = fixed.json["meshes"][0]["primitives"][0]["attributes"]["TEXCOORD_0"]
            self.assertNotEqual(uv_index, 1)
            self.assertNotIn("sparse", fixed.json["accessors"][uv_index])
            self.assertIn("sparse", fixed.json["accessors"][1])
            self.assertEqual(fixed.json["buffers"][0]["byteLength"], len(fixed.bin_chunk))
            check = audit_mod.audit_file(out, std())
            self.assertTrue(check.ok, [f.message for f in check.errors])

    def test_fix_preserves_unknown_chunks(self):
        chunk_type = 0x12345678
        payload = bytearray(fixtures.generate("overlap"))
        payload.extend(struct.pack("<II", 4, chunk_type) + b"KEEP")
        struct.pack_into("<I", payload, 8, len(payload))
        with tempfile.TemporaryDirectory() as tmp:
            result, _source, out = self._fix(bytes(payload), Path(tmp))
            self.assertTrue(result.changed)
            fixed = glb.parse(out)
            self.assertIn((chunk_type, b"KEEP"), fixed.chunks)
            self.assertIn(struct.pack("<II", 4, chunk_type) + b"KEEP", out.read_bytes())
            self.assertTrue(audit_mod.audit_file(out, std()).ok)

    def test_external_buffer_repair_is_rejected_without_output(self):
        doc = glb.parse_bytes(fixtures.generate("overlap"))
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "external.glb"
            (Path(tmp) / "geometry.bin").write_bytes(doc.bin_chunk)
            doc.json["buffers"][0]["uri"] = "geometry.bin"
            source.write_bytes(glb.make_glb(doc.json, doc.bin_chunk))
            out = Path(tmp) / "should-not-exist.glb"
            with self.assertRaises(glb.GltfError):
                repair.fix_file(source, std(), out_path=out)
            self.assertFalse(out.exists())

    def test_fix_preserves_island_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, source, out = self._fix(fixtures.generate("overlap"), Path(tmp))
            before_doc = glb.parse(source)
            after_doc = glb.parse(out)
            before = mesh.load(before_doc).primitives[0]
            after = mesh.load(after_doc).primitives[0]
            before_islands = islands_mod.extract(before)
            after_islands = islands_mod.extract(after)
            self.assertEqual(len(before_islands), len(after_islands))
            for old, new in zip(before_islands, after_islands):
                self.assertEqual(old.vertices, new.vertices)
                ratios = []
                verts = old.vertices
                for i in range(len(verts)):
                    for j in range(i + 1, len(verts)):
                        d0 = math.dist(before.uvs[verts[i]], before.uvs[verts[j]])
                        d1 = math.dist(after.uvs[verts[i]], after.uvs[verts[j]])
                        if d0 > 1e-12:
                            ratios.append(d1 / d0)
                self.assertGreater(len(ratios), 0)
                self.assertLess(max(ratios) - min(ratios), 1e-6,
                                f"island {old.index} was not scaled uniformly")

    def test_fix_does_not_touch_3d_geometry(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, source, out = self._fix(fixtures.generate("overlap"), Path(tmp))
            before_doc = glb.parse(source)
            after_doc = glb.parse(out)
            before = mesh.load(before_doc).primitives[0].positions
            after = mesh.load(after_doc).primitives[0].positions
            self.assertEqual(before, after)
            self.assertEqual(after_doc.bin_chunk[:len(before_doc.bin_chunk)], before_doc.bin_chunk)
            self.assertEqual(after_doc.json["accessors"][0], before_doc.json["accessors"][0])
            self.assertEqual(after_doc.json["accessors"][2], before_doc.json["accessors"][2])
            self.assertEqual(after_doc.json["bufferViews"][0], before_doc.json["bufferViews"][0])
            self.assertEqual(after_doc.json["bufferViews"][2], before_doc.json["bufferViews"][2])

    def test_fix_is_idempotent_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, _source, out = self._fix(fixtures.generate("overlap"), Path(tmp))
            second_out = Path(tmp) / "second.glb"
            second = repair.fix_file(out, std(), out_path=second_out)
            self.assertFalse(second.changed)
            self.assertEqual(out.read_bytes(), second_out.read_bytes())

    def test_fix_leaves_a_clean_file_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, source, out = self._fix(fixtures.generate("clean"), Path(tmp))
            self.assertFalse(result.changed)
            self.assertEqual(source.read_bytes(), out.read_bytes())

    def test_fix_reports_what_it_cannot_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, _source, _out = self._fix(fixtures.generate("degenerate"), Path(tmp))
            self.assertTrue(any("degenerate" in note for note in result.remaining) or not result.changed)

    def test_repacked_layout_keeps_islands_inside_the_tile(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, _source, out = self._fix(fixtures.generate("overlap"), Path(tmp))
            data = audit_mod.audit_file(out, std())
            for pa in data.primitives:
                for island in pa.islands:
                    u0, v0, u1, v1 = island.uv_bbox
                    self.assertGreaterEqual(u0, -1e-6)
                    self.assertGreaterEqual(v0, -1e-6)
                    self.assertLessEqual(u1, 1 + 1e-6)
                    self.assertLessEqual(v1, 1 + 1e-6)


class TestStandards(unittest.TestCase):
    def test_explicit_zero_values_are_not_replaced_by_defaults(self):
        import copy
        data = copy.deepcopy(std().data)
        data["repair"]["padding_px"] = 0.0
        data["texel_density"]["tolerance"] = 0.0
        custom = standard_mod.Standard(data)
        self.assertEqual(custom.repair_padding_px, 0.0)
        self.assertEqual(custom.density_tolerance, 0.0)
    def test_rejects_non_finite_numbers_and_non_boolean_flags(self):
        import copy
        for section, key, value in (("texel_density", "budget_px_per_m", float("nan")),
                                    ("texel_density", "tolerance", float("inf")),
                                    ("texture", "allow_mirrored_uv", "false"),
                                    ("repair", "enabled", "true")):
            data = copy.deepcopy(std().data)
            data[section][key] = value
            with self.subTest(section=section, key=key, value=value):
                self.assertTrue(standard_mod.validate(data))

    def test_repair_padding_cannot_be_below_the_audited_requirement(self):
        import copy
        data = copy.deepcopy(std().data)
        data["repair"]["padding_px"] = 1.0
        self.assertTrue(any("below the audited padding" in problem
                            for problem in standard_mod.validate(data)))


class TestCommandLine(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run([sys.executable, "-B", "-m", "assetlint", *args], cwd=str(SCRIPTS),
                              capture_output=True, text=True)

    def test_check_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            clean = Path(tmp) / "clean.glb"
            clean.write_bytes(fixtures.generate("clean"))
            dirty = Path(tmp) / "overlap.glb"
            dirty.write_bytes(fixtures.generate("overlap"))
            self.assertEqual(self._run("check", str(clean)).returncode, 0)
            bad = self._run("check", str(dirty))
            self.assertEqual(bad.returncode, 1)
            self.assertIn("uv_overlap", bad.stdout)
            self.assertEqual(self._run("check", str(Path(tmp) / "missing.glb")).returncode, 2)

    def test_check_json_is_a_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            dirty = Path(tmp) / "overlap.glb"
            dirty.write_bytes(fixtures.generate("overlap"))
            proc = self._run("check", str(dirty), "--json")
            body = json.loads(proc.stdout)
            self.assertFalse(body["ok"])
            self.assertIn("counts", body)
            self.assertTrue(any(f["code"] == "uv_overlap" for f in body["findings"]))

    def test_fix_writes_a_file_that_checks_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            dirty = Path(tmp) / "overlap.glb"
            dirty.write_bytes(fixtures.generate("overlap"))
            out = Path(tmp) / "out.glb"
            proc = self._run("fix", str(dirty), "--out", str(out))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue(out.exists())
            self.assertEqual(self._run("check", str(out)).returncode, 0)

    def test_fix_returns_one_when_unrepairable_errors_remain(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "mirrored.glb"
            source.write_bytes(fixtures.generate("mirrored"))
            out = Path(tmp) / "out.glb"
            proc = self._run("fix", str(source), "--out", str(out))
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertEqual(self._run("check", str(out)).returncode, 1)

    def test_fix_and_check_both_fail_on_unrepairable_t_junction(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "t.glb"
            source.write_bytes(fixtures.generate("t-junction"))
            out = Path(tmp) / "t.fixed.glb"
            fixed = self._run("fix", str(source), "--out", str(out))
            self.assertEqual(fixed.returncode, 1, fixed.stdout + fixed.stderr)
            self.assertIn("t_junction", fixed.stdout)
            self.assertEqual(self._run("check", str(out)).returncode, 1)

    def test_report_accepts_documented_json_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            clean = Path(tmp) / "clean.glb"
            clean.write_bytes(fixtures.generate("clean"))
            proc = self._run("report", str(clean), "--json")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue(json.loads(proc.stdout)["ok"])

    def test_nan_standard_is_rejected_not_used_to_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "single.glb"
            source.write_bytes(fixtures.generate("single-density"))
            bad_standard = Path(tmp) / "nan.toml"
            bad_standard.write_text(Path(std().path).read_text(encoding="utf-8").replace(
                "budget_px_per_m = 512.0", "budget_px_per_m = nan"), encoding="utf-8")
            proc = self._run("check", str(source), "--standard", str(bad_standard))
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            self.assertIn("finite number", proc.stderr)

    def test_directory_standard_returns_two_instead_of_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = self._run("check", "unused.glb", "--standard", tmp)
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            self.assertIn("assetlint:", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)

    def test_standards_lists_the_three_classes(self):
        proc = self._run("standards", "--json")
        self.assertEqual(proc.returncode, 0)
        ids = [row["id"] for row in json.loads(proc.stdout)]
        self.assertEqual(ids, ["character", "prop", "vehicle"])

    def test_selftest_passes(self):
        proc = self._run("selftest")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class TestPerformance(unittest.TestCase):
    def test_one_hundred_thousand_triangles_under_thirty_seconds(self):
        payload = fixtures.stress_grid()
        doc = glb.parse_bytes(payload)
        prim = mesh.load(doc).primitives[0]
        self.assertGreaterEqual(len(prim.triangles), 100_000)
        started = time.perf_counter()
        result = audit_mod.audit_document(doc, std(), "<stress>")
        elapsed = time.perf_counter() - started
        sys.stderr.write(f"\n  [perf] {len(prim.triangles)} triangles audited in {elapsed:.2f}s\n")
        self.assertLess(elapsed, 30.0)
        self.assertGreater(result.counts["islands"], 0)

    def test_two_hundred_megabyte_glb_parses_under_ten_seconds(self):
        payload = fixtures.huge_glb(200)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "huge.glb"
            path.write_bytes(payload)
            started = time.perf_counter()
            doc = glb.parse(path)
            elapsed = time.perf_counter() - started
            sys.stderr.write(f"\n  [perf] 200 MB GLB parsed in {elapsed:.2f}s\n")
            self.assertLess(elapsed, 10.0)
            self.assertEqual(doc.accessor(0).count, 4)


if __name__ == "__main__":
    unittest.main()
