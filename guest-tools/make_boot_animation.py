"""Make a small original Nexus animation; no upstream logos or proprietary assets."""
from pathlib import Path
import argparse
import io
import math
import zipfile
from PIL import Image, ImageDraw, ImageFont
from brand_profile import DEFAULT, load, validate

# Resolve the font by absolute path so a host without fontconfig metadata still
# renders the label instead of failing at image time.
FONT_CANDIDATES = ('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
                   '/usr/share/fonts/dejavu/DejaVuSans.ttf',
                   '/usr/share/fonts/TTF/DejaVuSans.ttf')


def font(size):
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    raise FileNotFoundError('DejaVu Sans is required to render the boot label')


def build(output, profile=None, icon=None):
    profile = validate(profile if profile is not None else DEFAULT)
    boot = profile['boot']
    output = Path(output)
    if output.exists():
        raise FileExistsError(output)
    label_font = font(40)
    badge = None
    if icon is not None:
        with Image.open(icon) as source:
            source.load()
            badge = source.convert('RGBA').resize((96, 96), Image.Resampling.LANCZOS)
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_STORED) as archive:
        archive.writestr('desc.txt', '960 540 12\np 0 0 part0\n')
        for frame in range(24):
            image = Image.new('RGB', (960, 540), boot['background'])
            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle((432, 152, 528, 248), 22, fill=boot['badge_fill'], outline=boot['accent'], width=3)
            if badge is not None:
                image.paste(badge, (432, 152), badge)
            elif profile is DEFAULT:
                draw.line([(459, 225), (459, 175), (501, 225), (501, 175)], fill=boot['foreground'], width=8)
            else:
                draw.text((480, 200), boot['badge_letter'], font=label_font, fill=boot['foreground'], anchor='mm')
            draw.text((480, 295), profile['os_label'], font=label_font, fill=boot['foreground'], anchor='mm')
            for dot in range(3):
                strength = int(100 + 130 * (1 + math.sin(frame * math.pi / 12 - dot)) / 2)
                x = 456 + dot * 24
                draw.ellipse((x - 4, 345, x + 4, 353), fill=(strength // 2, strength * 3 // 4, strength))
            stream = io.BytesIO(); image.save(stream, format='PNG')
            archive.writestr(f'part0/{frame:05}.png', stream.getvalue())


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('output')
    parser.add_argument('--profile', help='opt-in visual-only JSON profile')
    parser.add_argument('--icon', help='PNG badge to use in the animation')
    args = parser.parse_args()
    build(args.output, load(args.profile) if args.profile else None, args.icon)
