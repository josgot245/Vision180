"""Lokale Tests: Logik, Datenbank, Kalibrierung, API. Kein Internet nötig."""

from __future__ import annotations

import math
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np

from database.models import DartsRepository
from database.stats import player_stats
from game.base import ThrowData, TurnContext
from game.cricket import CricketMode
from game.engine import GameEngine
from game.x01 import X01Mode, checkout_suggestions
from vision.detector import CameraCalibration, DartDetector, DetectorConfig, classify_point


class TestBoardGeometry(unittest.TestCase):
    def test_bulls(self):
        self.assertEqual(classify_point(0, 0)["label"], "BULL")
        self.assertEqual(classify_point(0, 0)["score"], 50)
        self.assertEqual(classify_point(10, 0)["label"], "25")
        self.assertEqual(classify_point(10, 0)["score"], 25)

    def test_t20_and_d20(self):
        t20 = classify_point(0, 103)
        self.assertEqual((t20["segment"], t20["multiplier"], t20["score"]), (20, 3, 60))
        d20 = classify_point(0, 166)
        self.assertEqual((d20["segment"], d20["multiplier"], d20["score"]), (20, 2, 40))

    def test_double16(self):
        angle = math.radians(234)  # Segment 16 liegt bei 234°
        x, y = 166 * math.sin(angle), 166 * math.cos(angle)
        result = classify_point(x, y)
        self.assertEqual((result["segment"], result["multiplier"]), (16, 2))

    def test_miss_outside(self):
        self.assertEqual(classify_point(0, 200)["label"], "MISS")


class TestCalibration(unittest.TestCase):
    def test_homography_roundtrip(self):
        # Synthetische Kamera: Board-Ecken bei bekannten Bildkoordinaten
        image_points = [(320, 90), (950, 360), (640, 650), (310, 360)]
        board_points = [(0, 170), (170, 0), (0, -170), (-170, 0)]
        calib = CameraCalibration("test", np.eye(3))
        import cv2

        H = cv2.getPerspectiveTransform(
            np.asarray(image_points, dtype=np.float32),
            np.asarray(board_points, dtype=np.float32),
        )
        calib = CameraCalibration("test", H)
        for (u, v), (x, y) in zip(image_points, board_points):
            mx, my = calib.pixel_to_board(u, v)
            self.assertAlmostEqual(mx, x, delta=0.05)
            self.assertAlmostEqual(my, y, delta=0.05)
            px, py = calib.board_to_pixel(x, y)
            self.assertAlmostEqual(px, u, delta=0.05)
            self.assertAlmostEqual(py, v, delta=0.05)

    def test_fusion_rejects_single_camera(self):
        cfg = DetectorConfig()
        cfg.values["min_cameras"] = 2
        detector = DartDetector(cfg, repository=None)
        points = [("cam_top", 0.0, 103.0, 0.9)]
        self.assertIsNone(detector._fuse(points))
        points.append(("cam_left", 1.0, 102.0, 0.9))
        fused = detector._fuse(points)
        self.assertIsNotNone(fused)
        self.assertEqual(fused["segment"], 20)
        self.assertEqual(fused["multiplier"], 3)


    def test_refine_calibration_snaps_to_ring_edges(self):
        """Kanten-Verfeinerung verbessert eine versetzte Homografie deutlich."""
        import cv2

        detector = DartDetector(DetectorConfig(), repository=None)
        size = 1024
        scale = size / 530.0
        centre = (size // 2, size // 2)
        tex = np.full((size, size, 3), 200, dtype=np.uint8)
        for r_out, r_in in ((107, 99), (170, 162)):
            cv2.circle(tex, centre, int(round(r_out * scale)), (255, 255, 255), -1)
            cv2.circle(tex, centre, int(round(r_in * scale)), (200, 200, 200), -1)

        m_b2t = np.array(
            [[scale, 0.0, size / 2], [0.0, -scale, size / 2], [0.0, 0.0, 1.0]]
        )
        h_b2p = np.array(
            [[1.8, 0.25, 640.0], [-0.15, 1.9, 360.0], [0.0002, -0.0003, 1.0]]
        )
        frame = cv2.warpPerspective(
            tex, h_b2p @ np.linalg.inv(m_b2t), (1280, 720),
            borderValue=(128, 128, 128),
        )
        h_true = np.linalg.inv(h_b2p)
        shift = np.array([[1.0, 0.0, 3.0], [0.0, 1.0, -2.0], [0.0, 0.0, 1.0]])
        detector.calibrations["cam_top"] = CameraCalibration(
            "cam_top", shift @ h_true
        )

        result = detector.refine_calibration("cam_top", frame=frame, persist=False)
        self.assertTrue(result["applied"], result)
        self.assertGreaterEqual(result["points"], 40)
        self.assertLess(result["error_after_mm"], result["error_before_mm"])

        refined = detector.calibrations["cam_top"]
        errs = []
        for deg in range(0, 360, 30):
            a = math.radians(deg)
            bx, by = 130 * math.sin(a), 130 * math.cos(a)
            p = np.array([[[bx, by]]], dtype=np.float64)
            tu, tv = cv2.perspectiveTransform(p, h_b2p)[0, 0]
            ru, rv = refined.pixel_to_board(float(tu), float(tv))
            errs.append(math.hypot(ru - bx, rv - by))
        self.assertLess(float(np.mean(errs)), 3.0, errs)


class TestQuickCalibration(unittest.TestCase):
    """Zwei-Klick-Kalibrierung muss Board-Mitte, Radius und Drehung treffen."""

    def test_quick_calibration_maps_twenty_and_rotation(self):
        detector = DartDetector(DetectorConfig(), repository=None)
        result = detector.quick_calibrate("cam_top", [640.0, 360.0], [640.0, 260.0])
        self.assertAlmostEqual(result["radius"], 100.0)
        self.assertAlmostEqual(result["angle_deg"], 0.0)
        cal = detector.calibrations["cam_top"]

        # Der äußere 20-Sektor ist der Double-Ring -> D20.
        x, y = cal.pixel_to_board(640.0, 260.0)
        hit = classify_point(x, y)
        self.assertEqual(hit["segment"], 20)
        self.assertEqual(hit["multiplier"], 2)

        # Ein Punkt bei 103/170 des Radius muss T20 sein.
        x, y = cal.pixel_to_board(640.0, 360.0 - 100.0 * 103.0 / 170.0)
        hit = classify_point(x, y)
        self.assertEqual(hit["segment"], 20)
        self.assertEqual(hit["multiplier"], 3)

        # 90° im Uhrzeigersinn entspricht Board-rechts (Segment 6).
        x, y = cal.pixel_to_board(740.0, 360.0)
        hit = classify_point(x, y)
        self.assertEqual(hit["segment"], 6)

    def test_quick_calibration_with_rotated_board(self):
        detector = DartDetector(DetectorConfig(), repository=None)
        # 20-Feld liegt hier rechts oben statt oben.
        detector.quick_calibrate("cam_left", [600.0, 400.0], [680.0, 320.0])
        cal = detector.calibrations["cam_left"]
        x, y = cal.pixel_to_board(680.0, 320.0)
        hit = classify_point(x, y)
        self.assertEqual(hit["segment"], 20)
        self.assertEqual(hit["multiplier"], 2)


class TestDetectionPipeline(unittest.TestCase):
    """End-to-End-Test der Erkennung mit synthetischen Frames (keine Kamera)."""

    def test_reset_after_match_cancel(self):
        """Match-Abbruch: Takeout aufheben, Zähler nullen, steckende Darts sperren."""
        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        detector = DartDetector(cfg, repository=None, on_dart=lambda d: None)
        detector._scored_points = [(10.0, 20.0)]
        detector._suppressed_points = []
        detector._awaiting_takeout = True
        detector._occupancy_throws = 1
        detector.reset_after_match_cancel()
        self.assertFalse(detector._awaiting_takeout)
        self.assertEqual(detector._occupancy_throws, 0)
        self.assertEqual(detector._scored_points, [])
        self.assertEqual(detector._suppressed_points, [(10.0, 20.0)])

    def _synthetic_detector(self, darts, events):
        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "temporal_median_frames": 1,
            "baseline_warmup": 0,
            "stable_frames": 3,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        detector = DartDetector(
            cfg, repository=None, on_dart=darts.append,
            on_event=lambda kind, payload: events.append(kind),
        )
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        for camera_id in ("cam_top", "cam_left", "cam_right"):
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._baselines[camera_id] = np.full((720, 1280), 128, dtype=np.uint8)
            detector._baseline_std[camera_id] = np.zeros((720, 1280), dtype=np.float32)
            # Referenz wie nach gelernter Baseline: leeres Board (ROI-Form).
            detector._reference_gray[camera_id] = np.full(
                (605, 1075), 128, dtype=np.uint8
            )
        return detector

    @staticmethod
    def _feed_steps(detector, frame, steps):
        for _ in range(steps):
            for camera_id in detector.manager.workers:
                _, centers, motion = detector._motion_and_candidates(camera_id, frame)
                detector._motion_levels[camera_id] = motion
                detector._update_tracks(camera_id, centers)
            detector._state_step()

    @staticmethod
    def _dart_frame():
        import cv2

        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame, (630, 340), (650, 380), (20, 20, 20), -1)
        return frame

    @staticmethod
    def _hand_frame(extra_dart=False):
        import cv2

        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame, (200, 100), (900, 300), (200, 200, 200), -1)
        if extra_dart:
            cv2.rectangle(frame, (700, 340), (720, 380), (20, 20, 20), -1)
        return frame

    def test_hand_at_board_triggers_takeout(self):
        """Hand am Board -> Takeout statt Fehlwurf; leer -> hand_takeout_empty."""
        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        self._feed_steps(detector, self._dart_frame(), 12)
        self.assertEqual(len(darts), 1)

        self._feed_steps(detector, self._hand_frame(), 16)
        self.assertEqual(len(darts), 1, "Hand darf keinen Wurf erzeugen")
        self.assertIn("hand_at_board", events)
        self.assertIn("hand_takeout_empty", events)
        self.assertLess(events.index("hand_at_board"), events.index("hand_takeout_empty"))
        self.assertEqual(detector._occupancy_throws, 0)

    def test_hand_mask_blocks_scoring(self):
        """Solange die Hand (grosse Maskenflaeche) im Bild ist, wird nicht gewertet."""
        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        self._feed_steps(detector, self._hand_frame(extra_dart=True), 8)
        self.assertEqual(len(darts), 0)
        self.assertTrue(detector._awaiting_takeout)

    def test_hand_withdraws_dart_remains_resumes(self):
        """Hand weg, Dart steckt noch -> Takeout aufgehoben, kein Miss-Fill."""
        import cv2

        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        self._feed_steps(detector, self._dart_frame(), 12)
        self.assertEqual(len(darts), 1)

        # Hand beruehrt das Board, der gewertete Dart bleibt aber sichtbar
        # stecken (echter Fall: zweiter Dart bleibt im Board).
        hand_and_dart = self._hand_frame()
        cv2.rectangle(hand_and_dart, (630, 340), (650, 380), (20, 20, 20), -1)
        self._feed_steps(detector, hand_and_dart, 9)
        self.assertTrue(detector._awaiting_takeout)
        self._feed_steps(detector, self._dart_frame(), 16)
        self.assertFalse(detector._awaiting_takeout)
        self.assertIn("hand_takeout_cancelled", events)
        self.assertNotIn("hand_takeout_empty", events)
        self.assertEqual(len(darts), 1)

    def test_slowly_moving_blob_is_not_a_dart(self):
        """Langsam driftender Blob (Finger) wird vom Jitter-Gate verworfen."""
        import cv2

        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        for i in range(14):
            frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
            x = 560 + 6 * i
            cv2.rectangle(frame, (x, 340), (x + 20, 380), (20, 20, 20), -1)
            self._feed_steps(detector, frame, 1)
        self.assertEqual(len(darts), 0)

    def test_close_darts_both_scored(self):
        """Zweiter Dart 11 mm daneben zaehlt auch (Gruppierung, sequenziell).

        Die beiden Spitzen verschmelzen zu einer Komponente - der zweite
        Dart muss ueber den Referenz-Pfad (neue Pixel) gezaehlt werden.
        """
        import cv2

        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        frame1 = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame1, (636, 340), (644, 380), (20, 20, 20), -1)  # x=0
        self._feed_steps(detector, frame1, 12)
        self.assertEqual(len(darts), 1, f"erster Dart fehlt: {darts}")

        frame2 = frame1.copy()
        cv2.rectangle(frame2, (647, 340), (655, 380), (20, 20, 20), -1)  # x=11
        self._feed_steps(detector, frame2, 48)
        self.assertEqual(len(darts), 2, f"zweiter enger Dart fehlt: {darts}")
        self.assertEqual(detector._occupancy_throws, 2)

    def test_track_stability_latch_hysteresis(self):
        """Einmal ruhige Spur bleibt trotz Federung bestaetigt (Hysterese)."""
        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        for _ in range(4):
            confirmed = detector._update_tracks("cam_top", [(640.0, 360.0)])
        self.assertEqual(len(confirmed), 1)
        # Federung +-6 px (innerhalb 1,8x der 7-px-Toleranz): bleibt drin.
        for dx in (6.0, -6.0, 6.0, -6.0):
            confirmed = detector._update_tracks("cam_top", [(640.0 + dx, 360.0)])
        self.assertEqual(len(confirmed), 1)
        # Echte Drift darueber hinaus: faellt wieder raus.
        for dx in (20.0, 40.0, 60.0, 80.0):
            confirmed = detector._update_tracks("cam_top", [(640.0 + dx, 360.0)])
        self.assertEqual(len(confirmed), 0)

    def test_repeat_dart_same_spot_counts_again(self):
        """Zweiter Dart auf derselben Stelle zaehlt nach Zeitabstand erneut.

        Profi-Gruppierung: gleiche Spitze, Schaft zeigt in andere Richtung.
        Der normale Pfad sieht ihn als Duplikat (Spur benutzt) - der
        Referenz-Pfad (neue Pixel des Schafts) muss ihn als zweiten Dart
        zaehlen, solange er nicht sofort nach dem ersten Wurf auftritt.
        """
        import cv2

        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        frame1 = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame1, (636, 340), (644, 380), (20, 20, 20), -1)
        self._feed_steps(detector, frame1, 12)
        self.assertEqual(len(darts), 1, f"erster Dart fehlt: {darts}")
        self.assertEqual(detector._occupancy_throws, 1)

        # Warten wie zwischen zwei Wuerfen: keine Phantom-Wiederholung.
        self._feed_steps(detector, frame1, 30)
        self.assertEqual(len(darts), 1)

        # Zweiter Dart: gleiche Spitze, Schaft horizontal weg.
        frame2 = frame1.copy()
        cv2.rectangle(frame2, (640, 356), (690, 364), (20, 20, 20), -1)
        self._feed_steps(detector, frame2, 16)
        self.assertEqual(len(darts), 2, f"Wiederholungs-Dart fehlt: {darts}")
        self.assertEqual(detector._occupancy_throws, 2)

    def test_fresh_track_cluster_bypasses_new_pixel_check(self):
        """Neuer Dart zaehlt trotz leerem Neu-Pixel-Fenster (Schaft deckungsgleich).

        Live-Fall: S9-Spitze gefunden, aber vom Neu-Pixel-Fenster verworfen,
        weil der Schaft fast deckungsgleich ueber dem vorherigen Dart lag.
        Frische Spuren (nach dem letzten Wurf entstanden) sind echte Objekte
        und umgehen die Pruefung; alte Spuren bleiben streng geprueft
        (siehe test_shaft_phantom_cluster_is_rejected).
        """
        import cv2

        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "stable_frames": 3,
            "cooldown_frames": 0,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        cameras = ("cam_top", "cam_left", "cam_right")
        for camera_id in cameras:
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._motion_levels[camera_id] = 0.0

        # Referenz = aktuelles Bild (Dart 1 bei (0,103) gewertet, Dart 2 bei
        # (24,103) schon im Bild): Neu-Pixel-Fenster um Dart 2 ist leer,
        # weil sein Schaft deckungsgleich ueber Dart 1 liegt.
        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame, (636, 340), (644, 380), (20, 20, 20), -1)
        cv2.rectangle(frame, (660, 340), (668, 380), (20, 20, 20), -1)

        detector._reference_gray = {cam: frame.copy() for cam in cameras}
        detector._last_gray = {cam: frame for cam in cameras}
        detector._scored_points = [(0.0, 103.0)]
        detector._occupancy_throws = 1
        detector._score_track_watermark = 10
        detector.state = "STUCK"
        detector._stable_streak = 10
        detector._state_calls = 13
        # Frische Spuren des zweiten Darts (UID > Watermark), Board (24, 103).
        detector._confirmed = {
            cam: [Track(uid=50 + i, u=664.0, v=360.0, age=10)]
            for i, cam in enumerate(cameras)
        }

        for _ in range(3):
            detector._state_step()

        self.assertEqual(len(darts), 1, f"frischer Dart wurde nicht gewertet: {darts}")
        self.assertEqual(darts[0]["label"], "T1")  # (24, 103) = Segment 1, Triple-Ring
        self.assertAlmostEqual(darts[0]["x"], 24.0, places=1)

    def test_surround_miss_scores_via_candidates(self):
        """Spitze im Surround (r=188) zaehlt als Miss ueber den Normalpfad."""
        import cv2

        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame, (632, 255), (648, 295), (20, 20, 20), -1)  # (0, 188)
        self._feed_steps(detector, frame, 16)
        self.assertEqual(len(darts), 1, f"Surround-Miss fehlt: {darts}")
        self.assertEqual(darts[0]["label"], "MISS")
        self.assertEqual(darts[0]["segment"], 0)

    def test_jittery_stuck_dart_keeps_scoring_state(self):
        """Wackelnde Zentroiden duerfen den Takeout-Reset nicht ausloesen."""
        import cv2

        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        self._feed_steps(detector, self._dart_frame(), 12)
        self.assertEqual(len(darts), 1)
        self.assertEqual(detector._occupancy_throws, 1)

        for i in range(16):
            dx = 8 if i % 2 else -8
            frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
            cv2.rectangle(frame, (630 + dx, 340), (650 + dx, 380), (20, 20, 20), -1)
            self._feed_steps(detector, frame, 1)
        self.assertEqual(detector._occupancy_throws, 1)
        self.assertTrue(detector._scored_points)
        self.assertEqual(len(darts), 1)

        # Ruhig: Spur bestaetigt wieder, aber kein Duplikat-Wurf.
        self._feed_steps(detector, self._dart_frame(), 12)
        self.assertEqual(len(darts), 1)
        self.assertEqual(detector._occupancy_throws, 1)

    def test_third_dart_is_counted_with_two_stuck(self):
        """Dritter Dart zaehlt, obwohl zwei Darts im Board stecken.

        Die Hand-Flaeche wird gegen die Referenz (Board mit den zwei
        Darts) gemessen - die steckenden Darts selbst duerfen den dritten
        Wurf nicht per Masken-Gate blockieren.
        """
        import cv2

        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
        rects = [(620, 330, 660, 410), (700, 330, 740, 410), (780, 330, 820, 410)]
        for x1, y1, x2, y2 in rects:
            cv2.rectangle(frame, (x1, y1), (x2, y2), (20, 20, 20), -1)
            self._feed_steps(detector, frame.copy(), 18)
        self.assertEqual(len(darts), 3, f"drei Darts erwartet: {darts}")
        self.assertEqual(detector._occupancy_throws, 3)
        self.assertTrue(detector._awaiting_takeout)

    def test_takeout_timeout_clears_awaiting(self):
        """Haengt der Takeout zu lange, wird die Sperre aufgehoben (Failsafe).

        Gewertete Punkte bleiben erhalten - gesteckte Darts duerfen danach
        nicht doppelt zaehlen.
        """
        from vision.detector import Track

        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        detector.state = "STUCK"
        detector._awaiting_takeout = True
        detector._awaiting_was = True
        detector._awaiting_since_call = 1
        detector._state_calls = 2000
        detector._scored_points = [(90.0, -59.0)]
        detector._occupancy_throws = 1
        # Spur nahe dem gewerteten Punkt blockiert den normalen Reset.
        detector._confirmed = {
            "cam_top": [Track(uid=1, u=730.0, v=522.0, age=10)],
            "cam_left": [],
            "cam_right": [],
        }
        detector._state_step()
        self.assertFalse(detector._awaiting_takeout)
        self.assertEqual(detector._scored_points, [(90.0, -59.0)])
        self.assertEqual(detector._occupancy_throws, 1)
        self.assertIn("takeout_timeout", events)

    def test_takeout_ends_despite_junk_tracks(self):
        """Fremde Junk-Spuren nahe am Punkt duerfen den Takeout nicht blockieren.

        Nur die Spuren der gewerteten Darts selbst (Used-UIDs) zaehlen.
        Sind sie weg (Dart draussen), muss der Reset kommen - auch wenn
        eine ungenutzte Spur zufaellig in der Naehe liegt.
        """
        from vision.detector import Track

        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        detector.state = "STUCK"
        detector._awaiting_takeout = True
        detector._awaiting_was = True
        detector._awaiting_since_call = 1
        detector._state_calls = 5
        detector._scored_points = [(90.0, -59.0)]
        detector._occupancy_throws = 3
        # Used-Spur des gewerteten Darts ist weg (gezogen); nur eine
        # fremde Junk-Spur liegt noch in der Naehe des Punktes.
        detector._used_tracks = {"cam_top": {999}}
        junk = Track(uid=7, u=730.0, v=522.0, age=50)
        detector._tracks = {"cam_top": [junk]}
        detector._confirmed = {"cam_top": [junk]}
        for _ in range(14):
            detector._state_step()
        self.assertFalse(detector._awaiting_takeout)
        self.assertEqual(detector._scored_points, [])
        self.assertEqual(detector._occupancy_throws, 0)

    def test_tracking_timeout_returns_to_idle(self):
        """Haengt TRACKING zu lange (nie stabil), zurueck auf IDLE + Spuren weg."""
        from vision.detector import Track

        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        detector.state = "TRACKING"
        detector._tracking_since = 1
        detector._state_calls = 1000
        detector._confirmed = {
            "cam_top": [Track(uid=1, u=640.0, v=360.0, age=10)],
            "cam_left": [],
            "cam_right": [],
        }
        detector._state_step()
        self.assertEqual(detector.state, "IDLE")
        self.assertEqual(detector._tracks, {})
        self.assertIn("detector_idle", events)

    def test_bad_baseline_auto_relearn(self):
        """Anhaltend hohe Motion auf leerem Board -> Baseline wird neu gelernt."""
        darts, events = [], []
        detector = self._synthetic_detector(darts, events)
        detector.cfg.values["baseline_bad_motion_frames"] = 5
        for cid in ("cam_top", "cam_left", "cam_right"):
            detector._motion_levels[cid] = 10.0 if cid == "cam_right" else 0.4
        for _ in range(6):
            detector._state_step()
        self.assertNotIn("cam_right", detector._baselines)
        self.assertIn("cam_top", detector._baselines)
        self.assertIn("baseline_relearned", events)

    def test_dark_dart_becomes_a_throw(self):
        import cv2

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "temporal_median_frames": 1,
            "baseline_warmup": 0,
            "stable_frames": 3,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        darts: list = []
        events: list = []
        detector = DartDetector(
            cfg, repository=None, on_dart=darts.append,
            on_event=lambda kind, payload: events.append(kind),
        )

        # Pixel (640, 360) soll Board (0, 103) sein -> T20
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        for camera_id in ("cam_top", "cam_left", "cam_right"):
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._baselines[camera_id] = np.full((720, 1280), 128, dtype=np.uint8)
            detector._baseline_std[camera_id] = np.zeros((720, 1280), dtype=np.float32)

        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame, (630, 340), (650, 380), (20, 20, 20), -1)
        for _ in range(12):
            for camera_id in detector.manager.workers:
                _, centers, motion = detector._motion_and_candidates(camera_id, frame)
                detector._motion_levels[camera_id] = motion
                detector._update_tracks(camera_id, centers)
            detector._state_step()

        self.assertEqual(len(darts), 1, f"erwartet 1 Wurf, erhalten {len(darts)}")
        self.assertEqual(darts[0]["segment"], 20)
        self.assertEqual(darts[0]["multiplier"], 3)
        self.assertEqual(len(darts[0]["votes"]), 3)
        self.assertEqual(detector.state, "STUCK")

        # Dart wird entfernt: der Track verschwindet, ohne dass die globale
        # Bewegung jamais den removal_threshold erreicht. Trotzdem muss der
        # Detektor wieder IDLE werden, sonst werden weitere Würfe nie gezählt.
        clean = np.full((720, 1280, 3), 128, dtype=np.uint8)
        for _ in range(14):
            for camera_id in detector.manager.workers:
                _, centers, motion = detector._motion_and_candidates(camera_id, clean)
                detector._motion_levels[camera_id] = motion
                detector._update_tracks(camera_id, centers)
            detector._state_step()
        self.assertEqual(detector.state, "IDLE")
        self.assertIn("darts_removed", events)

        # Zweiter Dart muss wieder gezählt werden.
        for _ in range(12):
            for camera_id in detector.manager.workers:
                _, centers, motion = detector._motion_and_candidates(camera_id, frame)
                detector._motion_levels[camera_id] = motion
                detector._update_tracks(camera_id, centers)
            detector._state_step()
        self.assertEqual(len(darts), 2, "zweiter Wurf nach Entnahme fehlt")

    def test_two_blobs_use_tip_not_flight(self):
        """Ein Dart erzeugt zwei Blobs; gewertet werden muss die Spitze.

        Die Spitze steckt im Board und liegt näher an der Mitte als das Flight.
        Ohne den Filter in _state_step() fällt der gemittelte Punkt in das
        Single-Feld und der Wurf wird als S20 statt T20 gespeichert.
        """
        import cv2

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "temporal_median_frames": 1,
            "baseline_warmup": 0,
            "stable_frames": 3,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)

        # Board (0, 103) -> Pixel (640, 360): T20. Das Flight liegt weiter
        # außen bei Board (0, 143) -> Pixel (640, 320).
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        for camera_id in ("cam_top", "cam_left", "cam_right"):
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._baselines[camera_id] = np.full((720, 1280), 128, dtype=np.uint8)
            detector._baseline_std[camera_id] = np.zeros((720, 1280), dtype=np.float32)

        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame, (630, 340), (650, 380), (20, 20, 20), -1)  # Spitze
        cv2.rectangle(frame, (632, 305), (648, 335), (25, 25, 25), -1)  # Flight
        for _ in range(12):
            for camera_id in detector.manager.workers:
                _, centers, motion = detector._motion_and_candidates(camera_id, frame)
                detector._motion_levels[camera_id] = motion
                detector._update_tracks(camera_id, centers)
            detector._state_step()

        self.assertEqual(len(darts), 1, "Wurf mit zwei Blobs wurde nicht erkannt")
        self.assertEqual(darts[0]["segment"], 20)
        self.assertEqual(darts[0]["multiplier"], 3,
                         f"Flight statt Spitze gewertet: {darts[0]}")
        self.assertEqual(len(darts[0]["votes"]), 3)

    def test_three_darts_stay_in_board(self):
        """Ein Durchgang = drei Darts, die stecken bleiben.

        Der zweite und dritte Dart müssen erkannt werden, obwohl die vorherigen
        Darts weiter im Board stecken.
        """
        import cv2

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "temporal_median_frames": 1,
            "baseline_warmup": 0,
            "stable_frames": 3,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
            "cooldown_frames": 5,
        })
        darts: list = []
        events: list = []
        detector = DartDetector(
            cfg, repository=None, on_dart=darts.append,
            on_event=lambda kind, payload: events.append(kind),
        )

        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        for camera_id in ("cam_top", "cam_left", "cam_right"):
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._baselines[camera_id] = np.full((720, 1280), 128, dtype=np.uint8)
            detector._baseline_std[camera_id] = np.zeros((720, 1280), dtype=np.float32)

        def run(frame: np.ndarray, rounds: int) -> None:
            for _ in range(rounds):
                for camera_id in detector.manager.workers:
                    _, centers, motion = detector._motion_and_candidates(camera_id, frame)
                    detector._motion_levels[camera_id] = motion
                    detector._update_tracks(camera_id, centers)
                detector._state_step()

        # Dart 1: T20 (Pixel 640/360), Dart 2: S4, Dart 3: S14.
        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame, (630, 340), (650, 380), (20, 20, 20), -1)
        run(frame, 12)
        self.assertEqual(len(darts), 1, f"erster Dart fehlt: {darts}")
        self.assertEqual(darts[0]["label"], "T20")

        cv2.rectangle(frame, (690, 390), (710, 420), (20, 20, 20), -1)
        run(frame, 20)
        self.assertEqual(len(darts), 2, f"zweiter Dart fehlt: {darts}")
        self.assertNotEqual(darts[1]["label"], "T20")

        cv2.rectangle(frame, (560, 420), (580, 450), (20, 20, 20), -1)
        run(frame, 20)
        self.assertEqual(len(darts), 3, f"dritter Dart fehlt: {darts}")
        labels = [d["label"] for d in darts]
        self.assertEqual(len(set(labels)), 3, f"Wiederholung gewertet: {labels}")

        # Alle drei Darts werden entnommen -> bereit für den nächsten Durchgang.
        clean = np.full((720, 1280, 3), 128, dtype=np.uint8)
        run(clean, 20)
        self.assertEqual(detector.state, "IDLE")
        self.assertIn("darts_removed", events)
        self.assertEqual(detector._scored_points, [])
        self.assertEqual(len(darts), 3)

    def test_darts_already_in_board_are_not_suppressed(self):
        """Steckt Dart 2 schon im Board, wenn Dart 1 gewertet wird, bleibt er frisch.

        Live-Fall: drei schnelle Würfe, der Detektor war mit der Wertung noch
        nicht fertig, als der zweite Dart schon steckte. Die alte
        Markierung "alle bestätigten Spuren sind benutzt" hat ihn für immer
        unterdrückt.
        """
        import cv2

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "temporal_median_frames": 1,
            "baseline_warmup": 0,
            "stable_frames": 3,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
            "cooldown_frames": 5,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)

        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        for camera_id in ("cam_top", "cam_left", "cam_right"):
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._baselines[camera_id] = np.full((720, 1280), 128, dtype=np.uint8)
            detector._baseline_std[camera_id] = np.zeros((720, 1280), dtype=np.float32)

        def run(frame: np.ndarray, rounds: int) -> None:
            for _ in range(rounds):
                for camera_id in detector.manager.workers:
                    _, centers, motion = detector._motion_and_candidates(camera_id, frame)
                    detector._motion_levels[camera_id] = motion
                    detector._update_tracks(camera_id, centers)
                detector._state_step()

        # Dart 1 (T20) und Dart 2 (S4) stecken beide, bevor einer gewertet wird.
        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame, (630, 340), (650, 380), (20, 20, 20), -1)
        cv2.rectangle(frame, (690, 390), (710, 420), (20, 20, 20), -1)
        run(frame, 40)
        labels = [d["label"] for d in darts]
        self.assertEqual(len(darts), 2, f"beide Darts erwartet: {labels}")
        self.assertIn("T20", labels)
        self.assertEqual(len(set(labels)), 2, f"Wiederholung gewertet: {labels}")

        # Dritter Dart kommt hinzu, die ersten beiden bleiben stecken.
        cv2.rectangle(frame, (560, 420), (580, 450), (20, 20, 20), -1)
        run(frame, 40)
        labels = [d["label"] for d in darts]
        self.assertEqual(len(darts), 3, f"dritter Dart fehlt: {labels}")
        self.assertEqual(len(set(labels)), 3, f"Wiederholung gewertet: {labels}")

        clean = np.full((720, 1280, 3), 128, dtype=np.uint8)
        run(clean, 20)
        self.assertEqual(detector.state, "IDLE")
        self.assertEqual(detector._scored_points, [])
        self.assertEqual(len(darts), 3)

    def test_state_step_clusters_instead_of_innermost_per_camera(self):
        """Innerster Punkt pro Kamera kann Schaft eines fremden Darts sein.

        Die Wertung muss die kameruebergreifenden Spitzen-Cluster finden,
        auch wenn je Kamera ein anderer Punkt am naechsten an der Mitte liegt.
        """
        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "stable_frames": 3,
            "cooldown_frames": 2,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)

        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        cameras = ("cam_top", "cam_left", "cam_right")
        for camera_id in cameras:
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._motion_levels[camera_id] = 0.0

        def track(uid: int, x: float, y: float) -> Track:
            # H bildet Pixel (640, 360) -> Board (0, 103) ab.
            return Track(uid=uid, u=640.0 + x, v=463.0 - y, age=10)

        # Spitzen: A = T20 bei (0, 103), B = S6 bei (85, 0).
        # Extra Schaft-Punkte nur in je einer Kamera (innerste Punkte!).
        detector._confirmed = {
            "cam_top": [track(1, 0, 103), track(2, 85, 0)],
            "cam_left": [track(3, 0, 103), track(4, 85, 0), track(5, -10, 20)],
            "cam_right": [track(6, 0, 103), track(7, 85, 0), track(8, -30, -40)],
        }

        for _ in range(30):
            detector._state_step()

        labels = [d["label"] for d in darts]
        self.assertEqual(len(darts), 2, f"beide Spitzen erwartet: {labels}")
        self.assertEqual(set(labels), {"T20", "S6"}, f"falsche Wertung: {labels}")

    def test_takeout_wait_after_three_darts(self):
        """Nach drei Darts wird erst nach dem Entnehmen wieder gewertet.

        Live-Fall: Beim Herausziehen der Darts wurde ein Phantom-Dart
        gewertet. Nach dem dritten Dart muss die Wertung sperren, bis das
        Board leer ist; ein vierter Dart bleibt ohne Wertung.
        """
        import cv2

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "temporal_median_frames": 1,
            "baseline_warmup": 0,
            "stable_frames": 3,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
            "cooldown_frames": 5,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)

        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        for camera_id in ("cam_top", "cam_left", "cam_right"):
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._baselines[camera_id] = np.full((720, 1280), 128, dtype=np.uint8)
            detector._baseline_std[camera_id] = np.zeros((720, 1280), dtype=np.float32)

        def run(frame: np.ndarray, rounds: int) -> None:
            for _ in range(rounds):
                for camera_id in detector.manager.workers:
                    _, centers, motion = detector._motion_and_candidates(camera_id, frame)
                    detector._motion_levels[camera_id] = motion
                    detector._update_tracks(camera_id, centers)
                detector._state_step()

        frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame, (630, 340), (650, 380), (20, 20, 20), -1)  # T20
        run(frame, 12)
        cv2.rectangle(frame, (690, 390), (710, 420), (20, 20, 20), -1)
        run(frame, 12)
        cv2.rectangle(frame, (560, 420), (580, 450), (20, 20, 20), -1)
        run(frame, 20)
        self.assertEqual(len(darts), 3, f"drei Darts erwartet: {[d['label'] for d in darts]}")
        self.assertTrue(detector._awaiting_takeout)
        self.assertEqual(detector._occupancy_throws, 3)

        # Vierter Dart vor dem Entnehmen darf nicht gewertet werden.
        cv2.rectangle(frame, (730, 470), (750, 500), (20, 20, 20), -1)
        run(frame, 40)
        self.assertEqual(len(darts), 3, "vierter Dart vor Takeout wurde gewertet")

        # Alle Darts entnehmen -> Sperre loest sich, naechste Runde startet.
        clean = np.full((720, 1280, 3), 128, dtype=np.uint8)
        run(clean, 20)
        self.assertEqual(detector.state, "IDLE")
        self.assertFalse(detector._awaiting_takeout)
        self.assertEqual(detector._occupancy_throws, 0)

        nxt = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(nxt, (630, 340), (650, 380), (20, 20, 20), -1)
        run(nxt, 12)
        self.assertEqual(len(darts), 4, "erster Dart der naechsten Aufnahme fehlt")

    def test_begin_takeout_wait_blocks_until_board_empty(self):
        """Engine-Turn-Ende sperrt die Wertung, bis keine Punkte mehr da sind."""
        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "stable_frames": 3,
            "cooldown_frames": 2,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)

        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        cameras = ("cam_top", "cam_left", "cam_right")
        for camera_id in cameras:
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._motion_levels[camera_id] = 0.0

        def track(uid: int, x: float, y: float) -> Track:
            return Track(uid=uid, u=640.0 + x, v=463.0 - y, age=10)

        clusters = {
            "cam_top": [track(1, 0, 103), track(2, 85, 0)],
            "cam_left": [track(3, 0, 103), track(4, 85, 0)],
            "cam_right": [track(6, 0, 103), track(7, 85, 0)],
        }
        detector._confirmed = clusters
        detector.begin_takeout_wait()

        for _ in range(30):
            detector._state_step()
        self.assertEqual(darts, [], "trotz Takeout-Sperre wurde gewertet")
        self.assertTrue(detector._awaiting_takeout)

        # Board leeren -> Sperre loest sich.
        detector._confirmed = {camera_id: [] for camera_id in cameras}
        for _ in range(15):
            detector._state_step()
        self.assertFalse(detector._awaiting_takeout)
        self.assertEqual(detector.state, "IDLE")

        # Danach werden dieselben Spitzen wieder gewertet.
        detector._confirmed = clusters
        for _ in range(30):
            detector._state_step()
        labels = [d["label"] for d in darts]
        self.assertEqual(set(labels), {"T20", "S6"}, f"falsche Wertung: {labels}")
        self.assertEqual(len(darts), 2)

        # Undo ohne aktive Sperre darf den Zaehler nicht veraendern.
        count = detector._occupancy_throws
        detector.cancel_takeout_wait()
        self.assertEqual(detector._occupancy_throws, count)

    def test_tracking_returns_to_idle_without_candidates(self):
        """TRACKING ohne Kandidaten muss auf IDLE zurueckfallen.

        Live-Fall: Ein kurzer Blob startete die Verfolgung, loeste sich
        wieder auf - die UI zeigte danach dauerhaft "erwarte ruhige Lage",
        obwohl das Board leer war.
        """
        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({"stable_frames": 3})
        events: list = []
        detector = DartDetector(
            cfg, repository=None,
            on_event=lambda kind, payload: events.append(kind),
        )
        detector.state = "TRACKING"
        detector._confirmed = {"cam_top": [], "cam_left": [], "cam_right": []}
        detector._motion_levels = {
            "cam_top": 0.0, "cam_left": 0.0, "cam_right": 0.0,
        }
        for _ in range(5):
            detector._state_step()
        self.assertEqual(detector.state, "IDLE")
        self.assertIn("detector_idle", events)

    def test_reference_diff_fallback_scores_merged_dart(self):
        """Neuer Dart, dessen Spitze mit einem alten Schaft verschmilzt.

        Die normalen Kandidaten ergeben keinen kameruebergreifenden
        Cluster, aber die Pixel-Differenz zur Referenz (Stand nach dem
        letzten Wurf) enthaelt den neuen Dart klar - der Fallback muss
        ihn werten.
        """
        import cv2

        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "stable_frames": 3,
            "cooldown_frames": 0,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        cameras = ("cam_top", "cam_left", "cam_right")
        for camera_id in cameras:
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._motion_levels[camera_id] = 0.0

        frame1 = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame1, (630, 340), (650, 380), (20, 20, 20), -1)  # Dart 1
        # Dart 2 je Kamera um 30 px versetzt: Die neuen Spitzen liegen
        # 30 mm auseinander - nur mit dem groesseren Fallback-Radius
        # (38 mm) zu einem Cluster zu verbinden, nicht mit 22 mm.
        shifts = {"cam_top": 0, "cam_left": 30, "cam_right": -30}
        frames2 = {}
        for cam in cameras:
            frame2 = frame1.copy()
            x = 630 + shifts[cam]
            cv2.rectangle(frame2, (x, 303), (x + 20, 343), (20, 20, 20), -1)
            frames2[cam] = frame2

        detector._reference_gray = {cam: frame1.copy() for cam in cameras}
        detector._last_gray = frames2
        detector._scored_points = [(0.0, 103.0)]
        detector._occupancy_throws = 1
        detector.state = "STUCK"
        detector._stable_streak = 10
        detector._state_calls = 14  # naechster Schritt loest den Fallback aus
        detector._last_score_call = -1000  # letzter Wurf lange her (Repeat-Gate)
        # Normale Kandidaten: je Kamera ein anderer Punkt -> kein Cluster.
        detector._confirmed = {
            "cam_top": [Track(uid=10, u=640.0, v=335.0, age=10)],
            "cam_left": [Track(uid=11, u=700.0, v=403.0, age=10)],
            "cam_right": [Track(uid=12, u=580.0, v=403.0, age=10)],
        }

        for _ in range(4):  # 2. Referenz-Evaluierung (%3) = Doppel-Bestaetigung
            detector._state_step()

        self.assertEqual(len(darts), 1, f"Fallback-Wurf fehlt: {darts}")
        self.assertEqual(darts[0]["label"], "S20")
        self.assertEqual(detector._occupancy_throws, 2)
        self.assertEqual(len(detector._reference_gray), 3)

    def test_reference_fallback_runs_with_single_camera_candidates(self):
        """Fallback muss laufen, auch wenn nur eine Kamera Kandidaten hat.

        Live-Fall: Alle drei Darts auf S20 - die Spitzen der Darts 2/3
        waren als normale Kandidaten nur in cam_right sichtbar. Das
        Mindest-Kameras-Gate vor der Wertung hat den Fallback blockiert.
        """
        import cv2

        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "stable_frames": 3,
            "cooldown_frames": 0,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        cameras = ("cam_top", "cam_left", "cam_right")
        for camera_id in cameras:
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._motion_levels[camera_id] = 0.0

        frame1 = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame1, (630, 340), (650, 380), (20, 20, 20), -1)
        frame2 = frame1.copy()
        cv2.rectangle(frame2, (630, 303), (650, 343), (20, 20, 20), -1)

        detector._reference_gray = {cam: frame1.copy() for cam in cameras}
        detector._last_gray = {cam: frame2 for cam in cameras}
        detector._scored_points = [(0.0, 103.0)]
        detector._occupancy_throws = 1
        detector.state = "STUCK"
        detector._stable_streak = 10
        detector._state_calls = 14
        detector._last_score_call = -1000  # letzter Wurf lange her (Repeat-Gate)
        # Normale Kandidaten nur aus cam_right - kein normaler Cluster.
        detector._confirmed = {
            "cam_top": [],
            "cam_left": [],
            "cam_right": [Track(uid=99, u=700.0, v=403.0, age=10)],
        }

        for _ in range(4):  # 2. Referenz-Evaluierung (%3) = Doppel-Bestaetigung
            detector._state_step()

        self.assertEqual(len(darts), 1, f"Fallback trotz 1 Kamera fehlt: {darts}")
        self.assertEqual(darts[0]["label"], "S20")

    def test_reference_fallback_works_for_first_dart(self):
        """Fallback auch beim ersten Dart (Referenz = leere Baseline).

        Live-Fall: S12-Dart ohne 22-mm-Cluster (naechste Punkte 25 mm
        auseinander) - nur der Diff-Fallback mit 38 mm und den innersten
        Pixeln der Komponenten kann ihn werten.
        """
        import cv2

        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "stable_frames": 3,
            "cooldown_frames": 0,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        cameras = ("cam_top", "cam_left", "cam_right")
        for camera_id in cameras:
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._motion_levels[camera_id] = 0.0

        baseline = np.full((720, 1280, 3), 128, dtype=np.uint8)
        current = baseline.copy()
        cv2.rectangle(current, (630, 303), (650, 343), (20, 20, 20), -1)

        detector._reference_gray = {cam: baseline.copy() for cam in cameras}
        detector._last_gray = {cam: current for cam in cameras}
        detector.state = "TRACKING"
        detector._stable_streak = 10
        detector._state_calls = 14
        detector._confirmed = {
            "cam_top": [Track(uid=10, u=640.0, v=335.0, age=10)],
            "cam_left": [Track(uid=11, u=700.0, v=403.0, age=10)],
            "cam_right": [Track(uid=12, u=580.0, v=403.0, age=10)],
        }

        for _ in range(4):  # 2. Referenz-Evaluierung (%3) = Doppel-Bestaetigung
            detector._state_step()

        self.assertEqual(len(darts), 1, f"erster Dart per Fallback fehlt: {darts}")
        self.assertEqual(darts[0]["label"], "S20")
        self.assertEqual(detector._occupancy_throws, 1)

    def test_rejected_throw_does_not_consume_slot(self):
        """Abgelehnte Wuerfe (Engine-Fehler) bleiben frisch und werden erneut versucht."""
        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "stable_frames": 3,
            "cooldown_frames": 2,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        calls = {"n": 0}
        darts: list = []

        def flaky(payload):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("kein aktives Match")
            darts.append(payload)
            return True

        detector = DartDetector(cfg, repository=None, on_dart=flaky)
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        cameras = ("cam_top", "cam_left", "cam_right")
        for camera_id in cameras:
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._motion_levels[camera_id] = 0.0
        detector.state = "TRACKING"
        detector._stable_streak = 10
        detector._confirmed = {
            cam: [Track(uid=i + 1, u=640.0, v=360.0, age=10)]
            for i, cam in enumerate(cameras)
        }

        detector._state_step()  # erster Versuch schlaegt fehl
        self.assertEqual(detector._occupancy_throws, 0)
        self.assertEqual(detector._scored_points, [])
        self.assertEqual(darts, [])

        for _ in range(10):
            detector._state_step()
        self.assertEqual(len(darts), 1, "Wurf wurde nach Ablehnung nicht erneut versucht")
        self.assertEqual(detector._occupancy_throws, 1)
        self.assertEqual(len(detector._scored_points), 1)

    def test_note_throw_undone_frees_scored_dart(self):
        """Undo gibt den gewerteten Punkt an den Detektor zurueck."""
        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        detector = DartDetector(cfg, repository=None, on_dart=lambda p: None)
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        track = Track(uid=7, u=640.0, v=360.0, age=10)
        for camera_id in ("cam_top", "cam_left", "cam_right"):
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
        detector._tracks = {"cam_top": [track], "cam_left": [], "cam_right": []}
        detector._confirmed = {"cam_top": [track], "cam_left": [], "cam_right": []}
        detector._used_tracks = {"cam_top": {7}}
        detector._scored_points = [(0.0, 103.0)]
        detector._occupancy_throws = 1
        detector._awaiting_takeout = True

        detector.note_throw_undone()

        self.assertEqual(detector._scored_points, [])
        self.assertEqual(detector._suppressed_points, [(0.0, 103.0)])
        self.assertEqual(detector._occupancy_throws, 0)
        self.assertFalse(detector._awaiting_takeout)
        # Spur bleibt markiert: derselbe Dart wird nicht erneut gewertet.
        self.assertEqual(detector._used_tracks.get("cam_top", set()), {7})
        self.assertTrue(detector._is_scored_duplicate(0.0, 103.0))

    def test_shaft_phantom_cluster_is_rejected(self):
        """Alter Schaft als Cluster darf keinen neuen Wurf ausloesen.

        Die Punkte existieren schon in der Referenz (Stand nach dem
        letzten Wurf) - die Neu-Pixel-Pruefung verwirft den Cluster,
        ein echter neuer Dart mit neuen Pixeln wird gewertet.
        """
        import cv2

        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "stable_frames": 3,
            "cooldown_frames": 0,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        cameras = ("cam_top", "cam_left", "cam_right")
        for camera_id in cameras:
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._motion_levels[camera_id] = 0.0

        # Dart 1 (Spitze y340-380 + Schaft y300-340) ist schon gewertet.
        frame1 = np.full((720, 1280, 3), 128, dtype=np.uint8)
        cv2.rectangle(frame1, (630, 300), (650, 380), (20, 20, 20), -1)

        detector._reference_gray = {cam: frame1.copy() for cam in cameras}
        detector._last_gray = {cam: frame1.copy() for cam in cameras}
        detector._scored_points = [(0.0, 103.0)]
        detector._occupancy_throws = 1
        detector.state = "STUCK"
        detector._stable_streak = 10
        detector._state_calls = 14
        detector._score_track_watermark = 99  # Schaft-Spur ist alt (vor dem Wurf)
        # Phantom: Schaft-Punkt (Board (0,143)) in allen Kameras.
        detector._confirmed = {
            cam: [Track(uid=10 + i, u=640.0, v=320.0, age=10)]
            for i, cam in enumerate(cameras)
        }

        detector._state_step()
        self.assertEqual(darts, [], "alter Schaft wurde als neuer Dart gewertet")
        self.assertEqual(detector._occupancy_throws, 1)

        # Echter neuer Dart mit neuen Pixeln -> wird gewertet.
        frame2 = frame1.copy()
        cv2.rectangle(frame2, (690, 390), (710, 420), (20, 20, 20), -1)
        detector._last_gray = {cam: frame2 for cam in cameras}
        detector._confirmed = {
            cam: [Track(uid=20 + i, u=700.0, v=405.0, age=10)]
            for i, cam in enumerate(cameras)
        }
        detector._state_calls = 2  # naechster Schritt ist ein Movement-Schritt (%3)
        detector._state_step()
        self.assertEqual(len(darts), 1, "echter neuer Dart wurde nicht gewertet")
        self.assertEqual(darts[0]["label"], "S4")
        self.assertEqual(detector._occupancy_throws, 2)

    def test_reference_fallback_detects_miss_outside_board(self):
        """Dart im Surround (ausserhalb des Rings) wird als Miss gewertet."""
        import cv2

        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "stable_frames": 3,
            "cooldown_frames": 0,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        cameras = ("cam_top", "cam_left", "cam_right")
        for camera_id in cameras:
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._motion_levels[camera_id] = 0.0

        baseline = np.full((720, 1280, 3), 128, dtype=np.uint8)
        current = baseline.copy()
        # Surround-Bereich rechts: Board (180..220, 93..108) -> Miss.
        cv2.rectangle(current, (820, 355), (860, 370), (20, 20, 20), -1)

        detector._reference_gray = {cam: baseline.copy() for cam in cameras}
        detector._last_gray = {cam: current for cam in cameras}
        detector.state = "TRACKING"
        detector._stable_streak = 10
        detector._state_calls = 14
        detector._confirmed = {
            "cam_top": [Track(uid=10, u=640.0, v=335.0, age=10)],
            "cam_left": [Track(uid=11, u=700.0, v=403.0, age=10)],
            "cam_right": [Track(uid=12, u=580.0, v=403.0, age=10)],
        }

        for _ in range(4):  # 2. Referenz-Evaluierung (%3) = Doppel-Bestaetigung
            detector._state_step()

        self.assertEqual(len(darts), 1, f"Miss wurde nicht gewertet: {darts}")
        self.assertEqual(darts[0]["label"], "MISS")
        self.assertEqual(darts[0]["segment"], 0)
        self.assertEqual(detector._occupancy_throws, 1)

    def test_takeout_ends_when_tips_are_gone_despite_artifacts(self):
        """Takeout endet, wenn keine Spur mehr nahe einem gewerteten Dart liegt.

        Live-Fall: Nach dem Entnehmen blieben Rest-Blobs an den Ringen
        (Baseline leicht verschoben), total_points wurde nie 0 und der
        Detektor hing dauerhaft im Takeout.
        """
        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "stable_frames": 3,
            "cooldown_frames": 0,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
            "removal_frames": 3,
        })
        detector = DartDetector(cfg, repository=None, on_dart=lambda p: True)
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        cameras = ("cam_top", "cam_left", "cam_right")
        for camera_id in cameras:
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._motion_levels[camera_id] = 0.0
        detector.state = "STUCK"
        detector._awaiting_takeout = True
        detector._occupancy_throws = 3
        detector._scored_points = [(0.0, 103.0)]
        # Artefakt-Tracks fernab der gewerteten Spitzen (Board (150, 0)).
        detector._confirmed = {
            cam: [Track(uid=50 + i, u=790.0, v=463.0, age=10)]
            for i, cam in enumerate(cameras)
        }

        detector._state_step()
        self.assertTrue(detector._awaiting_takeout)
        detector._state_step()
        detector._state_step()

        self.assertEqual(detector.state, "IDLE")
        self.assertFalse(detector._awaiting_takeout)
        self.assertEqual(detector._scored_points, [])
        self.assertEqual(detector._occupancy_throws, 0)

    def test_undone_dart_is_not_rescored_while_stuck(self):
        """Undo -> derselbe steckende Dart wird nicht automatisch neu gewertet.

        Live-Schleife: Undo (z. B. T20 wurde als S20 gewertet) loeste sofort
        eine erneute, identisch falsche Wertung desselben Darts aus.
        """
        from vision.detector import Track

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        cfg.values.update({
            "stable_frames": 3,
            "cooldown_frames": 0,
            "confirm_max_motion": 100.0,
            "removal_threshold": 100.0,
            "removal_frames": 3,
        })
        darts: list = []
        detector = DartDetector(cfg, repository=None, on_dart=darts.append)
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        cameras = ("cam_top", "cam_left", "cam_right")
        for camera_id in cameras:
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            detector._motion_levels[camera_id] = 0.0
        detector.state = "STUCK"
        detector._stable_streak = 10
        detector._scored_points = [(0.0, 103.0)]
        detector._occupancy_throws = 1
        detector._confirmed = {
            cam: [Track(uid=10 + i, u=640.0, v=360.0, age=10)]
            for i, cam in enumerate(cameras)
        }

        detector.note_throw_undone()
        for _ in range(6):
            detector._state_step()
        self.assertEqual(darts, [], "zurueckgenommener Dart wurde erneut gewertet")
        self.assertEqual(detector._occupancy_throws, 0)

        # Dart entnehmen -> Reset hebt die Sperre auf.
        detector._confirmed = {cam: [] for cam in cameras}
        for _ in range(6):
            detector._state_step()
        self.assertEqual(detector.state, "IDLE")
        self.assertEqual(detector._suppressed_points, [])

        # Gleicher Fleck neu geworfen -> wird wieder gewertet.
        detector._confirmed = {
            cam: [Track(uid=20 + i, u=640.0, v=360.0, age=10)]
            for i, cam in enumerate(cameras)
        }
        for _ in range(8):
            detector._state_step()
        self.assertEqual(len(darts), 1)
        self.assertEqual(darts[0]["label"], "T20")

    def test_board_view_composite_and_markers(self):
        """Frontalansicht: Kameras in die Boardebene verzerren + Dart-Marker."""
        import cv2

        cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
        detector = DartDetector(cfg, repository=None)
        H = np.asarray([[1.0, 0.0, -640.0], [0.0, -1.0, 463.0], [0.0, 0.0, 1.0]])
        frames = {}
        for camera_id in ("cam_top", "cam_left", "cam_right"):
            detector.calibrations[camera_id] = CameraCalibration(camera_id, H.copy())
            frame = np.full((720, 1280, 3), 128, dtype=np.uint8)
            cv2.rectangle(frame, (630, 340), (650, 380), (20, 20, 20), -1)
            frames[camera_id] = frame

        raw = detector.board_view(size=440, frames=frames)
        self.assertIsNotNone(raw)
        image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(image.shape, (440, 440, 3))

        # Einzelkamera-Ansicht (Kalibrierungs-Panel) funktioniert ebenfalls.
        single = detector.board_view(size=440, camera_id="cam_top", frames=frames)
        self.assertIsNotNone(single)
        single_img = cv2.imdecode(np.frombuffer(single, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(single_img.shape, (440, 440, 3))

        # Gewertete Darts werden als Marker eingezeichnet.
        detector._scored_points = [(0.0, 103.0)]
        marked = detector.board_view(size=440, frames=frames)
        marked_img = cv2.imdecode(np.frombuffer(marked, dtype=np.uint8), cv2.IMREAD_COLOR)
        region = (slice(110, 160), slice(195, 245))
        diff = np.abs(
            marked_img[region].astype(int) - image[region].astype(int)
        ).max()
        self.assertGreater(int(diff), 40, "Dart-Marker fehlt in der Board-Ansicht")


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = DartsRepository(os.path.join(self.tmp.name, "test.db"))

    def tearDown(self):
        self.repo.dispose()
        self.tmp.cleanup()

    def test_player_crud(self):
        p = self.repo.create_player("Alice", "#ff0000")
        self.assertEqual(p.name, "Alice")
        self.repo.update_player(p.id, color="#00ff00")
        players = self.repo.list_players()
        self.assertEqual(players[0].color, "#00ff00")
        self.assertTrue(self.repo.delete_player(p.id))

    def test_match_leg_throw_correction(self):
        p1 = self.repo.create_player("A")
        p2 = self.repo.create_player("B")
        match = self.repo.create_match("x01", [p1.id, p2.id], settings={"start_score": 501})
        leg = self.repo.ensure_leg(match.id, 1, 1)
        throw = self.repo.log_throw(
            match_id=match.id, leg_id=leg.id, player_id=p1.id,
            round_no=1, dart_no=1, segment=20, multiplier=3, x=0, y=103,
        )
        self.assertEqual(throw.score, 60)
        self.assertEqual(throw.label, "T20")
        corrected = self.repo.correct_throw(throw.id, 25, 2)
        self.assertEqual(corrected.score, 50)
        self.assertEqual(corrected.source, "manual")
        self.assertEqual(len(self.repo.list_throws(match.id)), 1)


class TestGameModes(unittest.TestCase):
    def test_x01_bust_and_checkout(self):
        mode = X01Mode([1], {"start_score": 501, "out_mode": "double"})
        mode.begin_turn(1, 1)
        for dart, multiplier in ((20, 3), (20, 3), (20, 1)):
            mode.apply(ThrowData(dart, multiplier), TurnContext(1, 1, 1))
        self.assertEqual(mode.remaining[1], 361)

        mode2 = X01Mode([1], {"start_score": 40, "out_mode": "double"})
        mode2.begin_turn(1, 1)
        mode2.apply(ThrowData(20, 3), TurnContext(1, 1, 1))  # 60 > 40 -> Bust
        self.assertTrue(mode2.turn_over)
        self.assertEqual(mode2.remaining[1], 40)
        self.assertIn("bust", mode2.messages)

        mode3 = X01Mode([1], {"start_score": 40, "out_mode": "double"})
        mode3.begin_turn(1, 1)
        mode3.apply(ThrowData(20, 2), TurnContext(1, 1, 1))
        self.assertTrue(mode3.finished)
        self.assertEqual(mode3.winner_id, 1)

    def test_checkout_suggestions(self):
        suggestions = checkout_suggestions(170)
        self.assertTrue(suggestions)
        self.assertIn("T20 T20 BULL", suggestions)
        # Winmau-Tabelle (Ashdown) ist die erste Empfehlung.
        self.assertEqual(checkout_suggestions(170)[0], "T20 T20 BULL")
        self.assertEqual(checkout_suggestions(41)[0], "S9 D16")
        self.assertEqual(checkout_suggestions(82)[0], "BULL D16")
        self.assertEqual(checkout_suggestions(99)[0], "T19 S10 D16")
        self.assertEqual(checkout_suggestions(100)[0], "T20 D20")
        self.assertEqual(checkout_suggestions(167)[0], "T20 T19 BULL")
        for bogey in (159, 162, 163, 165, 166, 168, 169):
            self.assertEqual(checkout_suggestions(bogey), [], bogey)

    def test_checkout_table_routes_are_valid(self):
        from game.x01 import _TABLE_ROUTES

        def value(label: str) -> int:
            if label == "BULL":
                return 50
            if label == "25":
                return 25
            return int(label[1:]) * {"S": 1, "D": 2, "T": 3}[label[0]]

        for remaining, route in _TABLE_ROUTES.items():
            parts = route.split()
            self.assertEqual(sum(value(p) for p in parts), remaining, route)
            self.assertTrue(
                parts[-1].startswith("D") or parts[-1] == "BULL", route
            )

    def test_cricket_scoring(self):
        mode = CricketMode([1, 2], {"style": "standard"})
        mode.begin_turn(1, 1)
        for _ in range(3):
            mode.apply(ThrowData(20, 3), TurnContext(1, 1, 1))
        self.assertEqual(mode.marks[1][20], 3)
        mode.apply(ThrowData(20, 3), TurnContext(1, 1, 2))
        self.assertEqual(mode.points[1], 180)  # 3 Treffer nach dem Schließen à 60 Punkte


class TestEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = DartsRepository(os.path.join(self.tmp.name, "engine.db"))
        self.repo.create_player("Alice")
        self.repo.create_player("Bob")
        self.engine = GameEngine(self.repo)

    def tearDown(self):
        self.repo.dispose()
        self.tmp.cleanup()

    def test_turn_rotation_and_correction_replay(self):
        state = self.engine.start_match("x01", [1, 2], {"start_score": 501, "out_mode": "double"})
        self.assertEqual(state["active_player_id"], 1)
        self.engine.add_throw({"segment": 20, "multiplier": 3, "source": "manual"})
        self.engine.add_throw({"segment": 20, "multiplier": 3, "source": "manual"})
        self.engine.add_throw({"segment": 20, "multiplier": 3, "source": "manual"})
        state = self.engine.state()
        self.assertEqual(state["active_player_id"], 2)
        self.assertEqual(state["remaining"][1], 321)

        throws = [t for t in state["throws"] if t["player_id"] == 1]
        self.assertEqual(len(throws), 3)
        corrected = self.engine.correct_throw(throws[0]["id"], 25, 2)
        self.assertEqual(corrected["remaining"][1], 501 - (50 + 60 + 60))
        self.assertEqual(corrected["active_player_id"], 2)

    def test_record_remaining_misses(self):
        """Hand-Takeout: offene Darts der Aufnahme werden Miss, Zug endet."""
        self.engine.start_match("x01", [1, 2], {"start_score": 501, "out_mode": "double"})
        # Ohne begonnenen Zug passiert nichts
        state = self.engine.record_remaining_misses()
        self.assertEqual(state["active_player_id"], 1)
        self.assertEqual(state["throws"], [])

        self.engine.add_throw({"segment": 20, "multiplier": 3, "source": "manual"})
        state = self.engine.record_remaining_misses()
        throws = [t for t in state["throws"] if t["player_id"] == 1]
        self.assertEqual([t["label"] for t in throws], ["T20", "MISS", "MISS"])
        self.assertEqual(state["active_player_id"], 2)
        self.assertEqual(state["remaining"][1], 441)
        self.assertEqual(state["dart_no"], 1)

    def test_throw_emits_state_for_ui(self):
        """Das Scoreboard hängt am state-Event, nicht am throw-Event."""
        events: list = []
        engine = GameEngine(
            self.repo, emitter=lambda kind, payload: events.append((kind, payload))
        )
        engine.start_match("x01", [1, 2], {"start_score": 501, "out_mode": "double"})
        events.clear()
        engine.add_throw({"segment": 20, "multiplier": 3, "source": "manual"})
        states = [payload for kind, payload in events if kind == "state"]
        self.assertTrue(states, "nach dem Wurf wurde kein state-Event gesendet")
        self.assertEqual(states[-1]["remaining"][1], 441)
        self.assertEqual(states[-1]["turn_total"], 60)

    def test_bust_flag_is_recomputed_on_correction(self):
        self.engine.start_match("x01", [1, 2], {"start_score": 40, "out_mode": "double"})
        payload = self.engine.add_throw({"segment": 20, "multiplier": 3})
        self.assertTrue(payload["busted"])
        throw_id = payload["throw_id"]
        rows = self.repo.list_throws(self.engine.match_id)
        self.assertTrue(rows[0].busted)

        state = self.engine.correct_throw(throw_id, 20, 2)
        rows = self.repo.list_throws(self.engine.match_id)
        self.assertFalse(rows[0].busted)
        self.assertTrue(state["finished"])

    def test_all_modes_start(self):
        for mode in ("x01", "cricket", "tactics", "around_the_clock",
                     "shanghai", "count_up", "bobs_27", "killer"):
            state = self.engine.start_match(mode, [1, 2], {"start_score": 501})
            self.assertEqual(state["mode"], mode)
            self.engine.add_throw({"segment": 20, "multiplier": 3})

    def test_stats(self):
        self.engine.start_match("x01", [1, 2], {"start_score": 501})
        for _ in range(3):
            self.engine.add_throw({"segment": 20, "multiplier": 3})
        stats = player_stats(self.repo, 1)
        self.assertIn("general", stats)
        self.assertIn("x01", stats)
        self.assertEqual(stats["general"]["darts"], 3)
        self.assertEqual(stats["x01"]["180s"], 1)


class TestAPI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        from fastapi.testclient import TestClient

        from api.server import create_app

        settings = {
            "db_path": os.path.join(self.tmp.name, "api.db"),
            "server": {"host": "127.0.0.1", "port": 8000},
            "vision": {"enabled": False, "simulate": False, "frame_fps": 5},
            "audio": {"enabled": False, "language": "de-DE"},
            "game": {"start_score": 501, "bot_target_average": 60},
        }
        self.client = TestClient(create_app(settings, ROOT))
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.tmp.cleanup()

    def test_health_players_match_throw(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])

        for name in ("Alice", "Bob"):
            r = self.client.post("/api/players", json={"name": name})
            self.assertEqual(r.status_code, 201)
        players = self.client.get("/api/players").json()
        ids = [p["id"] for p in players]
        self.assertEqual(len(ids), 2)

        r = self.client.post("/api/match/start", json={
            "mode": "x01", "players": ids,
            "settings": {"start_score": 501, "out_mode": "double"},
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["mode"], "x01")

        r = self.client.post("/api/throw/manual", json={"segment": 20, "multiplier": 3})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["throw"]["score"], 60)

        state = self.client.get("/api/match/state").json()
        self.assertEqual(state["remaining"][str(ids[0])], 441)

        r = self.client.get(f"/api/stats/{ids[0]}")
        self.assertEqual(r.status_code, 200)
        self.assertIn("general", r.json())

    def test_websocket(self):
        # Ein Spieler erzeugt ein created_at-datetime. Das hello-Event muss
        # trotzdem über die reine json.dumps-Verbindung gehen können.
        self.client.post("/api/players", json={"name": "WS-Test"})
        with self.client.websocket_connect("/ws") as ws:
            data = ws.receive_json()
            self.assertEqual(data["event"], "hello")
            names = [p["name"] for p in data["payload"]["players"]]
            self.assertIn("WS-Test", names)
            created = [p["created_at"] for p in data["payload"]["players"]
                       if p["name"] == "WS-Test"][0]
            self.assertIsInstance(created, str)

    def test_restore_last_match_after_restart(self):
        """Nach einem Neustart muss das letzte laufende Match geladen sein.

        Sonst lehnt add_throw() jeden erkannten Dart mit 'Kein aktives Match'
        ab und es wird dauerhaft nothing gewertet.
        """
        from api.server import AppState

        settings = {
            "db_path": os.path.join(self.tmp.name, "api.db"),
            "audio": {"enabled": False},
            "game": {"restore_last_match": True},
        }
        repo = DartsRepository(settings["db_path"])
        p1 = repo.create_player("Restore A")
        p2 = repo.create_player("Restore B")
        match = repo.create_match("x01", [p1.id, p2.id], settings={"start_score": 501})
        repo.ensure_leg(match.id, 1, 1)
        repo.dispose()

        fresh = AppState(settings, ROOT)
        state = fresh.engine.state()
        self.assertEqual(state["match_id"], match.id,
                         "laufendes Match wurde beim Start nicht wiederhergestellt")
        fresh.shutdown()

    def test_match_resume_endpoint(self):
        r = self.client.post("/api/players", json={"name": "Resume A"})
        pid = r.json()["id"]
        r = self.client.post("/api/match/start", json={
            "mode": "x01", "players": [pid],
            "settings": {"start_score": 501},
        })
        match_id = r.json()["match_id"]
        r = self.client.post("/api/match/resume", json={"match_id": match_id})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["match_id"], match_id)

    def test_cancel_match(self):
        """Match abbrechen: kein aktives Match, DB-Status cancelled,
        Würfe bleiben in der Historie, neues Match danach möglich."""
        r = self.client.post("/api/players", json={"name": "Cancel A"})
        pid = r.json()["id"]
        r = self.client.post("/api/match/start", json={
            "mode": "x01", "players": [pid],
            "settings": {"start_score": 501, "out_mode": "double"},
        })
        match_id = r.json()["match_id"]
        r = self.client.post("/api/throw/manual", json={"segment": 20, "multiplier": 1})
        self.assertEqual(r.status_code, 200)

        r = self.client.post("/api/match/cancel")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["match_id"])
        self.assertEqual(r.json()["throws"], [])

        state = self.client.get("/api/match/state").json()
        self.assertIsNone(state["match_id"])

        matches = self.client.get("/api/matches").json()
        cancelled = [m for m in matches if m["id"] == match_id]
        self.assertTrue(cancelled)
        self.assertEqual(cancelled[0]["status"], "cancelled")
        self.assertIsNone(cancelled[0].get("winner_id"))

        # Würfe bleiben in der Historie erhalten
        throws = self.client.get(f"/api/throws?match_id={match_id}").json()
        self.assertEqual(len(throws), 1)

        # Erneutes Abbrechen ohne aktives Match ist harmlos, neues Match geht
        r = self.client.post("/api/match/cancel")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["match_id"])
        r = self.client.post("/api/match/start", json={
            "mode": "x01", "players": [pid],
            "settings": {"start_score": 501, "out_mode": "double"},
        })
        self.assertEqual(r.status_code, 200)
        self.assertNotEqual(r.json()["match_id"], match_id)


class TestWebUI(unittest.TestCase):
    """Statisches UI-Regressionstest: keine toten $('#id')-Selektoren."""

    def test_all_dom_selectors_exist(self):
        import re

        with open(os.path.join(ROOT, "web", "js", "app.js"), encoding="utf-8") as fh:
            js = fh.read()
        with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as fh:
            html = fh.read()

        selectors = {
            m.group(1)
            for m in re.finditer(r"\$\(\s*['\"]#([A-Za-z0-9_-]+)['\"]", js)
            if not re.match(r"\s*\+", js[m.end():])  # $('#tab-' + name)
        }
        html_ids = set(re.findall(r"\bid\s*=\s*['\"]([A-Za-z0-9_-]+)['\"]", html))
        self.assertFalse(
            sorted(selectors - html_ids),
            "app.js spricht nicht vorhandene HTML-IDs an – "
            "der hello-Handler würde abbrechen",
        )


class TestAutodartsSafety(unittest.TestCase):
    """Unsere Software darf autodarts nicht die Kamera-Controls verstellen."""

    def test_vision_config_does_not_override_camera_controls(self):
        import json

        with open(os.path.join(ROOT, "config", "vision.json"), encoding="utf-8") as fh:
            cfg = json.load(fh)
        self.assertFalse(
            cfg.get("set_camera_controls", False),
            "set_camera_controls muss standardmäßig false sein",
        )
        self.assertFalse(
            cfg.get("auto_level", False),
            "auto_level darf Kamera-Controls nicht ungefragt setzen",
        )

    def test_detector_defaults_are_non_destructive(self):
        from vision.detector import DEFAULT_CONFIG

        self.assertFalse(DEFAULT_CONFIG.get("set_camera_controls", False))
        self.assertFalse(DEFAULT_CONFIG.get("auto_level", False))


class TestVoicePack(unittest.TestCase):
    """Voice-Packs im darts-caller-Format werden korrekt aufgeloest."""

    def _pack(self):
        import tempfile
        from pathlib import Path

        from audio.caller import VoicePack

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        keys = [
            "0", "5", "25", "40", "50", "60", "180",
            "bull", "bullseye", "d20", "t20", "outside", "busted",
            "gameon", "gameshot_l1_n", "noscore",
            "matchshot", "you_require", "s1_l2_n", "leg_2",
        ]
        for key in keys:
            Path(temp.name, key + ".mp3").write_bytes(b"")
        Path(temp.name, "busted+1.mp3").write_bytes(b"")
        Path(temp.name, "notizen.txt").write_text("kein Clip", encoding="utf-8")
        return VoicePack(temp.name)

    def test_resolve_score_calls(self):
        pack = self._pack()
        self.assertEqual(pack.resolve("S5, 5"), ["5"])
        # Nur Feldname ansagen, Punktzahl nicht wiederholen.
        self.assertEqual(pack.resolve("T20, 60"), ["t20"])
        self.assertEqual(pack.resolve("D20, 40"), ["d20"])
        self.assertEqual(pack.resolve("BULL, 50"), ["bullseye"])
        self.assertEqual(pack.resolve("25, 25"), ["bull"])
        self.assertEqual(pack.resolve("MISS, 0"), ["outside"])

    def test_resolve_specials_and_missing_clips(self):
        pack = self._pack()
        self.assertEqual(pack.resolve("180!"), ["180"])
        self.assertEqual(pack.resolve("Bust"), ["busted"])
        self.assertEqual(pack.resolve("Game Shot", leg=1), ["gameshot_l1_n"])
        self.assertEqual(pack.resolve("No Score"), ["noscore"])
        self.assertEqual(pack.resolve("Game On"), ["gameon"])
        self.assertEqual(pack.resolve("Match Shot"), ["matchshot"])
        self.assertEqual(pack.resolve("You Require"), ["you_require"])
        self.assertEqual(pack.resolve("s1_l2_n"), ["s1_l2_n"])
        # Kein Clip vorhanden -> Ansage wird uebersprungen statt TTS zu nutzen.
        self.assertEqual(pack.resolve("Shanghai!"), [])
        self.assertEqual(pack.resolve("Unbekannter Text"), [])

    def test_variants_and_metadata(self):
        pack = self._pack()
        self.assertTrue(pack.has("busted"))
        self.assertGreaterEqual(pack.clips, 16)
        # Fehlender Clip fuehrt nicht zu einem falschen TTS-Rueckfall.
        self.assertEqual(pack.resolve("S7, 7"), [])


class TestCallerNonBlocking(unittest.TestCase):
    """Sprachausgabe darf einen Wurf-Request niemals blockieren."""

    def test_speak_returns_immediately(self):
        import time

        from audio.caller import Caller

        class SlowEngine:
            def setProperty(self, *args):
                pass

            def say(self, text):
                pass

            def runAndWait(self):
                time.sleep(2.0)

        caller = Caller(enabled=False, emitter=None)
        caller.enabled = True
        caller._engine = SlowEngine()
        caller._engine_tried = True
        start = time.monotonic()
        caller.speak("So sieht's aus")
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.5, f"speak() blockierte {elapsed:.2f}s")

    def test_speak_deduplicates_identical_text(self):
        """Gleicher Text kurz hintereinander wird nur einmal angesagt."""
        import time

        from audio.caller import Caller

        class CountingEngine:
            def __init__(self):
                self.calls = 0

            def setProperty(self, *args):
                pass

            def say(self, text):
                self.calls += 1

            def runAndWait(self):
                time.sleep(0.3)

        caller = Caller(enabled=False, emitter=None)
        caller.enabled = True
        engine = CountingEngine()
        caller._engine = engine
        caller._engine_tried = True

        caller.speak("S12, 12")
        caller.speak("S12, 12")  # Duplikat -> unterdrueckt
        caller.speak("S20, 20")
        time.sleep(1.0)
        self.assertEqual(engine.calls, 2, "identische Ansage wurde doppelt gesprochen")

        caller.speak("S12, 12")  # anderer Text dazwischen -> wieder erlaubt
        time.sleep(0.6)
        self.assertEqual(engine.calls, 3)

    def test_turn_end_announces_total_or_no_score(self):
        """Am Turn-Ende: Gesamtpunktzahl, bei Bust/drei Misses 'No Score'."""
        import time

        from audio.caller import Caller

        class CountingEngine:
            def __init__(self):
                self.texts = []

            def setProperty(self, *args):
                pass

            def say(self, text):
                self.texts.append(text)

            def runAndWait(self):
                time.sleep(0.1)

        caller = Caller(enabled=False, emitter=None)
        caller.enabled = True
        engine = CountingEngine()
        caller._engine = engine
        caller._engine_tried = True

        caller.call_event("turn_end", {"total": 85, "busted": False})
        caller.call_event("turn_end", {"total": 30, "busted": True})
        caller.call_event("turn_end", {"total": 180, "busted": False})
        caller.call_event("turn_end", {"total": 0, "busted": False})
        time.sleep(0.9)
        self.assertEqual(engine.texts, ["85", "No Score", "180", "No Score"])

    def test_match_start_speaks_game_on_and_leg(self):
        """Matchstart: 'Game On' + Set/Leg-Ansage, Matchende: Match Shot."""
        import time

        from audio.caller import Caller

        class CountingEngine:
            def __init__(self):
                self.texts = []

            def setProperty(self, *args):
                pass

            def say(self, text):
                self.texts.append(text)

            def runAndWait(self):
                time.sleep(0.05)

        caller = Caller(enabled=False, emitter=None)
        caller.enabled = True
        engine = CountingEngine()
        caller._engine = engine
        caller._engine_tried = True

        caller.call_event("match_started", {
            "set_index": 1, "leg_index": 1, "mode": "x01", "dart_no": 1,
            "checkout": [], "remaining": {1: 501}, "active_player_id": 1,
            "match_id": 9, "leg_id": 9, "round_no": 1,
        })
        time.sleep(0.3)
        caller.call_event("leg_started", {"set_index": 1, "leg_index": 2})
        time.sleep(0.3)
        caller.call_event("match_end", {})
        time.sleep(0.5)
        self.assertEqual(
            engine.texts,
            ["Game On", "s1_l1_n", "Game On", "s1_l2_n", "Match Shot"],
        )

    def test_turn_start_checkout_announcement(self):
        """Checkout-Call nur am Zugstart und nur einmal pro Zug."""
        import time

        from audio.caller import Caller

        class CountingEngine:
            def __init__(self):
                self.texts = []

            def setProperty(self, *args):
                pass

            def say(self, text):
                self.texts.append(text)

            def runAndWait(self):
                time.sleep(0.05)

        caller = Caller(enabled=False, emitter=None)
        caller.enabled = True
        engine = CountingEngine()
        caller._engine = engine
        caller._engine_tried = True

        state = {
            "mode": "x01", "dart_no": 1, "active_player_id": 1,
            "remaining": {1: 170}, "checkout": ["T20 T20 BULL"],
            "match_id": 9, "leg_id": 9, "round_no": 1, "leg_index": 1,
        }
        caller.call_event("state", dict(state))
        caller.call_event("state", dict(state))  # gleicher Zug -> keine Wiederholung
        time.sleep(0.9)
        state2 = dict(state)
        state2["round_no"] = 2
        caller.call_event("state", state2)
        time.sleep(0.5)
        self.assertEqual(engine.texts, ["You require 170", "You require 170"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
