"""One transform for training, evaluation and HTTP prediction; no centre crop."""
import io
import warnings

import torch
from PIL import Image, ImageOps, ImageStat, UnidentifiedImageError
from torchvision.transforms.functional import normalize, pil_to_tensor

MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 20_000_000


def decode_image(raw: bytes, max_bytes=MAX_BYTES) -> Image.Image:
    if not raw or len(raw) > max_bytes:
        raise ValueError(f'image must contain 1 byte to {max_bytes // (1024 * 1024)} MiB')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in ('JPEG', 'PNG'):
                    raise ValueError('only JPEG and PNG are supported')
                if image.width * image.height > MAX_PIXELS or min(image.size) < 64:
                    raise ValueError('image dimensions must be at least 64 and at most 20 million pixels')
                image.load()
                return ImageOps.exif_transpose(image).convert('RGB')
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise ValueError('image cannot be decoded safely') from exc


def is_blank(image: Image.Image) -> bool:
    return max(ImageStat.Stat(image.resize((64, 64))).stddev) < 3


def letterbox(image: Image.Image, config: dict) -> Image.Image:
    size = config['size']
    image = ImageOps.exif_transpose(image)
    mode = config.get('color_mode', 'rgb')
    if mode == 'grayscale_rgb':
        image = ImageOps.grayscale(image)
    elif mode != 'rgb':
        raise ValueError('unsupported preprocessing color mode')
    resized = ImageOps.contain(image.convert('RGB'),
                               (size, size), Image.Resampling.BILINEAR)
    canvas = Image.new('RGB', (size, size), tuple(config['padding_rgb']))
    canvas.paste(resized, ((size - resized.width) // 2, (size - resized.height) // 2))
    return canvas


def transform(image: Image.Image, config: dict) -> torch.Tensor:
    tensor = pil_to_tensor(letterbox(image, config)).to(torch.float32).div(255)
    return normalize(tensor, config['mean'], config['std'])
