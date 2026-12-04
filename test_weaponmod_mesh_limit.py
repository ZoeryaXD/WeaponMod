import unittest

import weaponmod_converter as converter


class WeaponMeshLimitTests(unittest.TestCase):
    def test_splits_mesh_by_triangles_and_remaps_vertex_attributes(self):
        mesh = {
            "name": "LowPoly_material_0",
            "positions": [[index, 0, 0] for index in range(5)],
            "normals": [[0, 0, 1] for _ in range(5)],
            "uv": [[index, 0] for index in range(5)],
            "bone_weights": [[[0, 1.0]] for _ in range(5)],
            "triangles": [[0, 1, 2], [2, 3, 4]],
        }

        parts = converter._split_source_mesh_by_vertex_limit(mesh, vertex_limit=4)

        self.assertEqual(len(parts), 2)
        self.assertEqual(
            [part["name"] for part in parts],
            ["LowPoly_material_0_part_001", "LowPoly_material_0_part_002"],
        )
        self.assertEqual([len(part["positions"]) for part in parts], [3, 3])
        self.assertEqual(parts[0]["triangles"], [[0, 1, 2]])
        self.assertEqual(parts[1]["triangles"], [[0, 1, 2]])
        self.assertEqual(parts[0]["positions"][-1], parts[1]["positions"][0])
        self.assertEqual(parts[1]["uv"], [[2, 0], [3, 0], [4, 0]])
        self.assertEqual(parts[1]["bone_weights"], [[[0, 1.0]]] * 3)

    def test_keeps_mesh_under_limit_unchanged(self):
        mesh = {
            "positions": [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
            "triangles": [[0, 1, 2]],
        }

        self.assertEqual(
            converter._split_source_mesh_by_vertex_limit(mesh, vertex_limit=3),
            [mesh],
        )


if __name__ == "__main__":
    unittest.main()
