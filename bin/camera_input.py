"""Capture a physical camera through PipeWire so other consumers can share it."""
import ctypes
import json
from pathlib import Path
import subprocess


def camera_serial(camera, nodes=None):
    path = Path(camera).resolve()
    if nodes is None:
        nodes = json.loads(subprocess.check_output(['pw-dump'], timeout=5))
    for node in nodes:
        props = node.get('info', {}).get('props', {})
        device = props.get('api.v4l2.path')
        if props.get('media.class') == 'Video/Source' and device and Path(device).resolve() == path:
            serial = str(props.get('object.serial', ''))
            if serial.isdecimal():
                return serial
    raise RuntimeError('This camera is not available through PipeWire. Check its connection and camera permissions.')


class MjpegDecoder:
    """Decode each camera packet once and reject libjpeg warning-level errors."""

    BGR = 1  # TJPF_BGR
    STOP_ON_WARNING = 8192  # TJFLAG_STOPONWARNING

    def __init__(self, width, height):
        self.width, self.height = width, height
        self.stride = width * 3
        try:
            self.library = ctypes.CDLL('libturbojpeg.so.0')
        except OSError as error:
            raise RuntimeError('MJPEG camera capture requires libjpeg-turbo.') from error
        length = ctypes.c_ulong
        integer = ctypes.c_int
        handle = ctypes.c_void_p
        field = ctypes.POINTER(integer)
        self.library.tjInitDecompress.restype = handle
        self.library.tjDecompressHeader3.argtypes = [handle, ctypes.c_char_p, length, field, field, field, field]
        self.library.tjDecompress2.argtypes = [handle, ctypes.c_char_p, length, ctypes.c_void_p,
                                               integer, integer, integer, integer, integer]
        self.library.tjDestroy.argtypes = [handle]
        self.handle = self.library.tjInitDecompress()
        if not self.handle:
            raise RuntimeError('Could not initialize the MJPEG camera decoder.')

    def decode(self, data):
        width, height, sampling, color_space = (ctypes.c_int() for _ in range(4))
        if self.library.tjDecompressHeader3(self.handle, data, len(data), ctypes.byref(width),
                                            ctypes.byref(height), ctypes.byref(sampling), ctypes.byref(color_space)):
            return None
        if (width.value, height.value) != (self.width, self.height):
            raise RuntimeError('Camera did not accept its selected full-resolution mode.')
        pixels = bytearray(self.stride * self.height)
        output = (ctypes.c_ubyte * len(pixels)).from_buffer(pixels)
        # JPEG decoders can conceal missing scan data and return a full-sized torn image.
        if self.library.tjDecompress2(self.handle, data, len(data), output, self.width, self.stride,
                                      self.height, self.BGR, self.STOP_ON_WARNING):
            return None
        return memoryview(pixels).toreadonly()

    def close(self):
        if self.handle:
            self.library.tjDestroy(self.handle)
            self.handle = None


class SharedCameraInput:
    """A bounded reader of the brokered camera; never opens /dev/video directly."""
    def __init__(self, camera, mode):
        import gi
        gi.require_version('Gst', '1.0')
        gi.require_version('GstVideo', '1.0')
        from gi.repository import Gst, GstVideo
        self.Gst, self.GstVideo = Gst, GstVideo
        self.pipeline = None
        self.decoder = None
        self.rejected_frames = 0
        self.width, self.height = int(mode['width']), int(mode['height'])
        self.fps = min(float(mode['fps']), 30)
        if not (0 < self.width <= 8192 and 0 < self.height <= 8192 and 0 < self.fps <= 30):
            raise ValueError('Invalid camera capture mode.')
        serial = camera_serial(camera)
        Gst.init(None)
        jpeg = mode.get('fourcc') == 'MJPG'
        self.pipeline = Gst.parse_launch(
            f'pipewiresrc use-bufferpool=false always-copy=true min-buffers=4 max-buffers=8 target-object={serial} ! '
            'capsfilter name=source_mode ! ' + ('' if jpeg else 'videoconvert ! video/x-raw,format=BGR ! ') +
            'appsink name=frames sync=false enable-last-sample=false max-buffers=1 drop=true')
        from fractions import Fraction
        rate = Fraction(self.fps).limit_denominator(1001)
        dimensions = f'width={self.width},height={self.height},framerate={rate.numerator}/{rate.denominator}'
        media = 'image/jpeg' if jpeg else 'video/x-raw'
        raw_format = {'YUYV': 'YUY2', 'NV12': 'NV12'}.get(mode.get('fourcc'))
        if not jpeg and raw_format:
            media += ',format=' + raw_format
        self.pipeline.get_by_name('source_mode').set_property('caps', Gst.Caps.from_string(f'{media},{dimensions}'))
        self.sink = self.pipeline.get_by_name('frames')
        if jpeg:
            self.decoder = MjpegDecoder(self.width, self.height)
        if self.pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            message = self.pipeline.get_bus().pop_filtered(Gst.MessageType.ERROR)
            detail = str(message.parse_error()[0]) if message else 'No camera format could be negotiated.'
            self.release()
            raise RuntimeError('Could not start shared camera capture: ' + detail)

    def read(self):
        Gst = self.Gst
        message = self.pipeline.get_bus().pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS)
        if message:
            detail = str(message.parse_error()[0]) if message.type == Gst.MessageType.ERROR else 'Camera stream ended.'
            raise RuntimeError('Shared camera capture failed: ' + detail)
        sample = self.sink.emit('try-pull-sample', 500 * Gst.MSECOND)
        if sample is None:
            return None
        buffer = sample.get_buffer()
        if buffer.get_flags() & (Gst.BufferFlags.CORRUPTED | Gst.BufferFlags.GAP):
            self.rejected_frames += 1
            return None
        if self.decoder is not None:
            data = self.decoder.decode(buffer.extract_dup(0, buffer.get_size()))
            if data is None:
                self.rejected_frames += 1
                return None
            return {'data': data, 'width': self.width, 'height': self.height, 'stride': self.decoder.stride}
        info = self.GstVideo.VideoInfo.new_from_caps(sample.get_caps())
        if info.width != self.width or info.height != self.height:
            raise RuntimeError('Camera did not accept its selected full-resolution mode.')
        meta = self.GstVideo.buffer_get_video_meta(buffer)
        stride = meta.stride[0] if meta is not None else info.stride[0]
        offset = meta.offset[0] if meta is not None else info.offset[0]
        length = stride * (self.height - 1) + self.width * 3
        if stride < self.width * 3 or buffer.get_size() < offset + length:
            self.rejected_frames += 1
            return None
        data = buffer.extract_dup(offset, length)
        return {'data': data, 'width': info.width, 'height': info.height, 'stride': stride}

    def release(self):
        if self.pipeline is not None:
            self.pipeline.set_state(self.Gst.State.NULL)
            self.pipeline = None
        if self.decoder is not None:
            self.decoder.close()
            self.decoder = None
