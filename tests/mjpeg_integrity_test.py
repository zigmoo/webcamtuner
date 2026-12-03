"""A damaged camera packet must not escape as a partly shifted picture."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

import cv2
import gi
import numpy as np

gi.require_version('Gst', '1.0')
gi.require_version('GstVideo', '1.0')
from gi.repository import Gst, GstVideo

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bin'))
from camera_input import MjpegDecoder, SharedCameraInput


class CaptureIntegrityTests(unittest.TestCase):
    def setUp(self):
        Gst.init(None)

    def camera(self, width, height, decoder=None):
        # Supply real GStreamer samples without opening a physical camera.
        camera = SharedCameraInput.__new__(SharedCameraInput)
        camera.Gst, camera.GstVideo = Gst, GstVideo
        camera.pipeline = Gst.Pipeline.new(None)
        camera.sink = Mock()
        camera.width, camera.height = width, height
        camera.decoder = decoder
        camera.rejected_frames = 0
        self.addCleanup(camera.release)
        return camera

    def sample(self, data, caps, flags=None, layout=None):
        buffer = Gst.Buffer.new_allocate(None, len(data), None)
        buffer.fill(0, data)
        if flags is not None:
            buffer.set_flags(flags)
        if layout is not None:
            width, height, stride, offset = layout
            GstVideo.buffer_add_video_meta_full(buffer, GstVideo.VideoFrameFlags.NONE,
                                                GstVideo.VideoFormat.BGR, width, height, 1,
                                                [offset, 0, 0, 0], [stride, 0, 0, 0])
        return Gst.Sample.new(buffer, Gst.Caps.from_string(caps), None, None)

    def test_camera_drops_a_torn_mjpeg_packet_and_keeps_reading(self):
        width, height = 640, 480
        y, x = np.indices((height, width))
        image = np.stack(((x // 16 % 2) * 180 + 24,
                          (y // 16 % 2) * 150 + 44,
                          ((x + y) // 16 % 2) * 150 + 64), axis=2).astype(np.uint8)
        okay, encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 90])
        self.assertTrue(okay)
        jpeg = encoded.tobytes()
        offset = round(len(jpeg) * .48)
        damaged = jpeg[:offset] + jpeg[offset + 99:]
        self.assertEqual(damaged[-2:], jpeg[-2:])
        caps = 'image/jpeg,width=640,height=480,framerate=30/1'
        camera = self.camera(width, height, MjpegDecoder(width, height))
        camera.sink.emit.side_effect = [self.sample(jpeg, caps), self.sample(damaged, caps), self.sample(jpeg, caps)]

        first = camera.read()
        self.assertIsNotNone(first)
        self.assertIsNone(camera.read())
        following = camera.read()
        self.assertEqual(camera.rejected_frames, 1)
        self.assertEqual(following['stride'], width * 3)
        self.assertEqual(len(following['data']), width * height * 3)
        self.assertEqual(first['data'], following['data'])

    def test_raw_frame_honors_video_metadata_after_a_corrupt_packet(self):
        camera = self.camera(4, 2)
        caps = 'video/x-raw,format=BGR,width=4,height=2,framerate=30/1'
        data = b'head' + bytes([10] * 12) + b'pad!' + bytes([20] * 12)
        good = self.sample(data, caps, layout=(4, 2, 16, 4))
        camera.sink.emit.side_effect = [self.sample(data, caps, Gst.BufferFlags.CORRUPTED), good]

        self.assertIsNone(camera.read())
        frame = camera.read()
        self.assertEqual(camera.rejected_frames, 1)
        self.assertEqual(frame['stride'], 16)
        self.assertEqual(frame['data'], data[4:])


if __name__ == '__main__':
    unittest.main()
