import json
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from opencv_camera_marker_window import (
    MarkerWindow,
    PREVIEW_FPS,
    PREVIEW_HEIGHT,
    PREVIEW_WIDTH,
    build_marker_record,
    build_camera_grid,
    compute_homography_from_records,
    load_marker_records,
    map_grid_click_to_source,
    parse_camera_indexes,
    parse_named_camera_sources,
    parse_marker_entry,
    save_marker_records,
)


class MarkerWindowInputTests(unittest.TestCase):
    def test_marker_window_uses_coordinate_calibration_camera_settings(self):
        self.assertEqual(1280, PREVIEW_WIDTH)
        self.assertEqual(720, PREVIEW_HEIGHT)
        self.assertEqual(25, PREVIEW_FPS)

    def test_parse_camera_indexes_accepts_one_to_four_indexes(self):
        self.assertEqual([1, 2, 4], parse_camera_indexes("1,2,4"))

    def test_parse_camera_indexes_rejects_more_than_four_indexes(self):
        with self.assertRaises(ValueError):
            parse_camera_indexes("1,2,3,4,5")

    def test_parse_named_camera_sources_keeps_directshow_paths(self):
        sources = parse_named_camera_sources(json.dumps([
            {"camera_id": 1, "label": "左側", "device_path": "@device-left"},
            {"camera_id": 3, "label": "右側", "device_path": "@device-right"},
        ]))

        self.assertEqual([1, 3], [source.camera_id for source in sources])
        self.assertEqual("@device-left", sources[0].device_path)

    def test_parse_marker_entry_requires_name_and_world_xy(self):
        record = parse_marker_entry("P12 500 180", (321, 456))

        self.assertEqual(record["id"], "P12")
        self.assertEqual(record["pixel_u"], 321.0)
        self.assertEqual(record["pixel_v"], 456.0)
        self.assertEqual(record["world_x_mm"], 500.0)
        self.assertEqual(record["world_y_mm"], 180.0)

    def test_parse_marker_entry_rejects_missing_world_coordinates(self):
        with self.assertRaises(ValueError):
            parse_marker_entry("P12", (321, 456))

    def test_marker_window_uses_prompted_name_and_world_coordinate(self):
        def prompt(pixel, default_id):
            return build_marker_record("BOX_A", pixel, 640, 275)

        marker = MarkerWindow(1, "GENERAL WEBCAM 1", Path("marked.json"), prompt_marker=prompt)
        marker.frozen_frame = np.zeros((720, 1280, 3), dtype=np.uint8)

        marker.on_mouse(cv2.EVENT_LBUTTONDOWN, 10, 20, None, None)

        self.assertEqual(list(marker.observations), ["BOX_A"])
        self.assertEqual(marker.observations["BOX_A"]["world_x_mm"], 640.0)
        self.assertEqual(marker.observations["BOX_A"]["world_y_mm"], 275.0)

    def test_save_single_record_keeps_raw_point_without_fake_homography(self):
        records = {
            "BOX_A": build_marker_record("BOX_A", (10, 20), 640, 275),
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "camera_1_marked_points.json"
            save_marker_records(output, 1, (720, 1280, 3), records, None)

            payload = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(payload["marker_observations"][0]["id"], "BOX_A")
        self.assertIsNone(payload["pixel_to_conveyor_homography"])
        self.assertIsNone(payload["fit_error_mm"])

    def test_named_camera_marker_save_records_stable_device_identity(self):
        from robot_control_web.camera_profile import camera_device_id, camera_marker_filename
        records = {"P01": build_marker_record("P01", (10, 20), 0, 0)}
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "camera_2_marked_points.json"
            device_id = camera_device_id("@device-a")
            save_marker_records(output, 2, (720, 1280, 3), records, None, device_id=device_id)
            payload = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(device_id, payload["device_id"])
        self.assertEqual(f"camera_{device_id}_marked_points.json", camera_marker_filename(device_id))

    def test_named_camera_does_not_load_unidentified_legacy_markers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "camera_2_marked_points.json"
            output.write_text(json.dumps({"camera_index": 2, "marker_observations": []}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unverified camera device"):
                load_marker_records(output, expected_camera_index=2, expected_device_id="device-a")

    def test_marker_window_loads_existing_records_from_output_json(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "camera_4_marked_points.json"
            output.write_text(json.dumps({
                "camera_index": 4,
                "marker_observations": [
                    {"id": "p11", "pixel_u": 10, "pixel_v": 20, "world_x_mm": 650, "world_y_mm": 70},
                    {"id": "p12", "pixel_u": 30, "pixel_v": 40, "world_x_mm": 650, "world_y_mm": 100},
                ],
            }), encoding="utf-8")

            marker = MarkerWindow(4, "右側", output)

        self.assertEqual(["p11", "p12"], list(marker.observations))
        self.assertEqual(650.0, marker.observations["p11"]["world_x_mm"])
        self.assertIn("Loaded 2 existing markers", marker.message)

    def test_loaded_record_can_be_overwritten_by_reusing_the_same_point_id(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "camera_4_marked_points.json"
            output.write_text(json.dumps({
                "camera_index": 4,
                "marker_observations": [
                    {"id": "p11", "pixel_u": 10, "pixel_v": 20, "world_x_mm": 650, "world_y_mm": 70},
                ],
            }), encoding="utf-8")
            marker = MarkerWindow(
                4,
                "右側",
                output,
                prompt_marker=lambda pixel, _default: build_marker_record("p11", pixel, 660, 80),
            )
            marker.frozen_frame = np.zeros((720, 1280, 3), dtype=np.uint8)

            marker.on_mouse(cv2.EVENT_LBUTTONDOWN, 50, 60, None, None)

        self.assertEqual(["p11"], list(marker.observations))
        self.assertEqual(50.0, marker.observations["p11"]["pixel_u"])
        self.assertEqual(660.0, marker.observations["p11"]["world_x_mm"])

    def test_delete_marker_by_id_removes_selected_record(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            marker = MarkerWindow(4, "右側", Path(temp_dir) / "camera_4_marked_points.json")
            marker.observations["p11"] = build_marker_record("p11", (10, 20), 650, 70)
            marker.observations["p12"] = build_marker_record("p12", (30, 40), 650, 100)

            marker.delete_marker("p11")

        self.assertEqual(["p12"], list(marker.observations))
        self.assertIn("Deleted p11", marker.message)

    def test_draw_view_mode_hides_header_crosshair_and_marker_overlay(self):
        marker = MarkerWindow(4, "右側", Path("camera_4_marked_points.json"))
        marker.observations["p11"] = build_marker_record("p11", (10, 20), 650, 70)
        frame = np.full((120, 160, 3), 128, dtype=np.uint8)

        display = marker.draw(frame, show_overlay=False)

        self.assertTrue(np.array_equal(frame, display))

    def test_draw_marking_mode_keeps_marker_overlay_visible(self):
        marker = MarkerWindow(4, "右側", Path("camera_4_marked_points.json"))
        marker.observations["p11"] = build_marker_record("p11", (10, 20), 650, 70)
        frame = np.full((120, 160, 3), 128, dtype=np.uint8)

        display = marker.draw(frame, show_overlay=True)

        self.assertFalse(np.array_equal(frame, display))

    def test_load_marker_records_rejects_json_for_a_different_camera(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "camera_4_marked_points.json"
            output.write_text(json.dumps({
                "camera_index": 3,
                "marker_observations": [
                    {"id": "p11", "pixel_u": 10, "pixel_v": 20, "world_x_mm": 650, "world_y_mm": 70},
                ],
            }), encoding="utf-8")

            with self.assertRaises(ValueError):
                load_marker_records(output, expected_camera_index=4)

    def test_compute_homography_uses_entered_world_coordinates(self):
        records = {
            "A": build_marker_record("A", (0, 0), 100, 200),
            "B": build_marker_record("B", (10, 0), 200, 200),
            "C": build_marker_record("C", (10, 10), 200, 300),
            "D": build_marker_record("D", (0, 10), 100, 300),
        }

        homography, _mask = compute_homography_from_records(records)
        pixel = np.array([[[5, 5]]], dtype=np.float32)
        world = cv2.perspectiveTransform(pixel, homography)[0][0]

        self.assertAlmostEqual(float(world[0]), 150.0, places=3)
        self.assertAlmostEqual(float(world[1]), 250.0, places=3)

    def test_build_camera_grid_keeps_two_cameras_in_one_left_right_image(self):
        frames = [
            np.zeros((480, 640, 3), dtype=np.uint8),
            np.zeros((480, 640, 3), dtype=np.uint8),
        ]

        grid = build_camera_grid(frames, ["A", "B"], 640, 480)

        self.assertEqual((480, 1280, 3), grid.shape)

    def test_build_camera_grid_keeps_four_cameras_in_one_quadrant_image(self):
        frames = [np.zeros((480, 640, 3), dtype=np.uint8) for _ in range(4)]

        grid = build_camera_grid(frames, ["A", "B", "C", "D"], 640, 480)

        self.assertEqual((960, 1280, 3), grid.shape)

    def test_map_grid_click_to_source_identifies_camera_cell_and_pixel(self):
        target = map_grid_click_to_source(
            650,
            10,
            camera_ids=[1, 3],
            frames=[np.zeros((480, 640, 3), dtype=np.uint8), np.zeros((480, 640, 3), dtype=np.uint8)],
            cell_width=640,
            cell_height=480,
        )

        self.assertEqual((3, (10.0, 10.0)), target)


if __name__ == "__main__":
    unittest.main()
