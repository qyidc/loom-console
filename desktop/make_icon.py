# Generate loom.ico: flat ghost (rounded head, dot eyes, wavy bottom),
# bright accent color on transparent background, multi-size ICO.
from PIL import Image, ImageDraw

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

ACCENT = (61, 220, 200, 255)   # bright teal accent
EYE = (13, 15, 14, 255)        # dark, matches app background

# Ghost body: dome head + torso
d.ellipse((128, 96, 896, 864), fill=ACCENT)          # rounded head/dome
d.rectangle((128, 480, 896, 760), fill=ACCENT)       # torso down to y=760

# Wavy bottom: 4 downward bumps (slightly narrower than quarter width,
# so the gaps between them read as notches)
qw = (896 - 128) / 4.0
bw = qw * 0.92
for i in range(4):
    x0 = 128 + i * qw + (qw - bw) / 2
    d.ellipse((x0, 640, x0 + bw, 880), fill=ACCENT)

# Two dot eyes
d.ellipse((352, 340, 462, 450), fill=EYE)
d.ellipse((562, 340, 672, 450), fill=EYE)

sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
# Pillow's ICO plugin downsamples the BASE image to each requested size and
# drops any size larger than the base — so the base must be the 1024 master.
img.save(
    r"C:\ai\loom-gui\desktop\loom.ico",
    format="ICO",
    sizes=[(s, s) for s in sizes],
)
img.resize((256, 256), Image.LANCZOS).save(r"C:\ai\loom-gui\desktop\ico_preview.png")
print("wrote loom.ico")