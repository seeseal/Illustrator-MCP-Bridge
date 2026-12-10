"""Raster readability validation shared by capture and export finalization."""
import io
from pathlib import Path

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class RasterValidationError(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def validate_raster(source, *, require_png=False, max_dimension=None, max_pixels=None):
    """Verify the container and decode pixels; headers alone are insufficient."""
    from PIL import Image, UnidentifiedImageError
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    if not data:
        raise RasterValidationError("empty_file", "Raster output is empty")
    if require_png and not data.startswith(PNG_SIGNATURE):
        reason = "truncated_png" if PNG_SIGNATURE.startswith(data) else "invalid_signature"
        raise RasterValidationError(reason, "Capture output does not contain a complete PNG signature")
    if data.startswith(PNG_SIGNATURE):
        offset = 8
        while True:
            if offset + 12 > len(data):
                raise RasterValidationError("truncated_png", "PNG output ends before a complete chunk/IEND")
            length = int.from_bytes(data[offset:offset + 4], "big")
            end = offset + 12 + length
            if end > len(data):
                raise RasterValidationError("truncated_png", "PNG chunk extends beyond output bytes")
            kind = data[offset + 4:offset + 8]
            offset = end
            if kind == b"IEND":
                break
    try:
        with Image.open(io.BytesIO(data)) as raster:
            if ((max_dimension is not None and max(raster.size) > max_dimension)
                    or (max_pixels is not None and raster.width * raster.height > max_pixels)):
                raise RasterValidationError("capture_budget_exceeded", "Raster exceeds capture budget")
            raster.verify()
        with Image.open(io.BytesIO(data)) as raster:
            raster.load()
            size = raster.size
            if min(size) < 1:
                raise ValueError("Raster dimensions must be positive")
            return size
    except RasterValidationError:
        raise
    except UnidentifiedImageError as exc:
        raise RasterValidationError("invalid_image", "Raster decoding failed: unrecognized image data") from exc
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise RasterValidationError("invalid_image", "Raster decoding failed: " + str(exc)) from exc
