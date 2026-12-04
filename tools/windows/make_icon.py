"""Draw an original, generic icon: a disc with a down arrow into a folder."""
import sys
from PIL import Image, ImageDraw

S = 256
img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
# folder
d.rounded_rectangle((20, 120, 236, 236), 22, fill=(214, 160, 60, 255))
d.rounded_rectangle((20, 100, 110, 140), 16, fill=(214, 160, 60, 255))
d.rounded_rectangle((20, 132, 236, 236), 22, fill=(240, 188, 82, 255))
# disc
d.ellipse((70, 14, 186, 130), fill=(200, 205, 215, 255), outline=(120, 126, 140, 255), width=6)
d.ellipse((114, 58, 142, 86), fill=(120, 126, 140, 255))
# arrow
d.polygon([(128, 214), (88, 168), (114, 168), (114, 132), (142, 132), (142, 168), (168, 168)],
          fill=(46, 110, 200, 255))
img.save(sys.argv[1], sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
