from pathlib import Path
import argparse
import colorsys
import hashlib
import json
import math
import random
import subprocess
import sys
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
import imageio_ffmpeg


ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "out"
STATE_DIR = ROOT / "state"
HISTORY_PATH = STATE_DIR / "history.json"
PENDING_PATH = STATE_DIR / "pending.json"
SAFETY_POLICY_PATH = ROOT / "config" / "safety_policy.json"

WIDTH = 1080
HEIGHT = 1920
FPS = 30
DURATION_SECONDS = 24
TOTAL_FRAMES = FPS * DURATION_SECONDS

SCALE = 0.55
W = int(WIDTH * SCALE)
H = int(HEIGHT * SCALE)

ALLOWED_STYLES = [1, 2, 3, 4]
BLOCKED_STYLES = [5]

STYLE_NAMES = {
    1: "Spirograph Traces",
    2: "Lissajous Curves",
    3: "Bouncing Balls in a Spinning Ring",
    4: "Orbit Trails",
}


def fail(message):
    print(f"GENERATOR FAILED: {message}")
    sys.exit(1)


def load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        fail(f"Could not read JSON file {path}: {exc}")


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def ensure_safety_policy():
    if not SAFETY_POLICY_PATH.exists():
        fail("Missing config/safety_policy.json")

    policy = load_json(SAFETY_POLICY_PATH)

    if policy.get("allowed_styles") != ALLOWED_STYLES:
        fail("Safety policy must allow only styles [1, 2, 3, 4]")

    if policy.get("blocked_styles") != BLOCKED_STYLES:
        fail("Safety policy must block style [5]")

    if policy.get("never_upload_without_approval") is not True:
        fail("Safety policy must require approval before upload")

    print("OK: Safety policy loaded. Style 5 is blocked.")


def ensure_pending_allows_preview_replacement():
    if not PENDING_PATH.exists():
        fail("Missing state/pending.json")

    pending_data = load_json(PENDING_PATH)
    pending = pending_data.get("pending")

    if pending is None:
        print("OK: No pending video is waiting for approval.")
        return

    if pending.get("upload_allowed") is False:
        print("OK: Existing non-uploadable preview can be replaced.")
        return

    fail("A previous uploadable/pending video exists. Refusing to generate a new one.")


def choose_next_style(requested_style=None):
    if requested_style is not None:
        if requested_style in BLOCKED_STYLES:
            fail("Style 5 is permanently blocked and cannot be generated.")
        if requested_style not in ALLOWED_STYLES:
            fail("Style must be one of: 1, 2, 3, 4")
        return requested_style

    if not HISTORY_PATH.exists():
        return 1

    history = load_json(HISTORY_PATH)
    videos = history.get("videos", [])

    used_styles = []
    for item in videos:
        style = item.get("style")
        if style in ALLOWED_STYLES:
            used_styles.append(style)

    if not used_styles:
        return 1

    last_style = used_styles[-1]
    if last_style not in ALLOWED_STYLES:
        return 1

    index = ALLOWED_STYLES.index(last_style)
    return ALLOWED_STYLES[(index + 1) % len(ALLOWED_STYLES)]


def make_rng(seed):
    return random.Random(seed)


def hsv_color(h, s=0.95, v=1.0):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, s, v)
    return int(r * 255), int(g * 255), int(b * 255)


def mix(c1, c2, amount):
    return (
        int(c1[0] * (1 - amount) + c2[0] * amount),
        int(c1[1] * (1 - amount) + c2[1] * amount),
        int(c1[2] * (1 - amount) + c2[2] * amount),
    )


def new_base(seed, progress):
    rng = make_rng(seed)

    y = np.linspace(0, 1, H, dtype=np.float32)[:, None]
    x = np.linspace(0, 1, W, dtype=np.float32)[None, :]

    top = np.array([2, 4, 18], dtype=np.float32)
    middle = np.array([5, 8, 28], dtype=np.float32)
    bottom = np.array([1, 2, 8], dtype=np.float32)

    upper_t = np.clip(y / 0.55, 0, 1)
    lower_t = np.clip((y - 0.55) / 0.45, 0, 1)

    upper_rows = top * (1 - upper_t) + middle * upper_t
    lower_rows = middle * (1 - lower_t) + bottom * lower_t
    row_gradient = np.where(y < 0.55, upper_rows, lower_rows)

    image_array = np.repeat(row_gradient[:, None, :], W, axis=1)

    vignette_x = np.abs(x - 0.5) * 2
    vignette_y = np.abs(y - 0.5) * 2
    vignette = np.clip(vignette_x * 0.45 + vignette_y * 0.35, 0, 1)

    image_array = image_array * (1 - vignette[:, :, None] * 0.35)
    image_array = np.clip(image_array, 0, 255).astype(np.uint8)

    image = Image.fromarray(image_array, mode="RGB")
    draw = ImageDraw.Draw(image, "RGBA")

    cx, cy = W // 2, H // 2 + int(42 * SCALE)

    for i in range(10):
        radius = int((120 + i * 90 + progress * 45) * SCALE)
        alpha = max(5, 38 - i * 3)
        color = hsv_color(0.56 + i * 0.035 + progress * 0.12, 0.6, 1.0)
        draw.ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius),
            outline=(color[0], color[1], color[2], alpha),
            width=max(1, int(2 * SCALE)),
        )

    for i in range(160):
        px = rng.randrange(0, W)
        py = rng.randrange(0, H)
        twinkle = 0.35 + 0.65 * abs(math.sin(progress * math.tau * 2 + i * 0.71))
        brightness = int(rng.randrange(32, 110) * twinkle)
        draw.point((px, py), fill=(brightness, brightness, min(255, brightness + 60), 120))

    return image


def add_bloom(base, glow_layer):
    blurred_big = glow_layer.filter(ImageFilter.GaussianBlur(radius=max(3, int(7 * SCALE))))
    blurred_small = glow_layer.filter(ImageFilter.GaussianBlur(radius=max(1, int(2.4 * SCALE))))
    combined = Image.alpha_composite(base.convert("RGBA"), blurred_big)
    combined = Image.alpha_composite(combined, blurred_small)
    combined = Image.alpha_composite(combined, glow_layer)
    return combined.convert("RGB")


def upscale(image):
    return image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)


def glow_circle(layer, x, y, radius, color, alpha=230):
    draw = ImageDraw.Draw(layer, "RGBA")
    for scale, a in [(5.2, 18), (3.1, 34), (1.8, 76), (1.0, alpha)]:
        r = radius * scale
        draw.ellipse(
            (x - r, y - r, x + r, y + r),
            fill=(color[0], color[1], color[2], a),
        )


def line_glow(draw, points, color, width, alpha):
    if len(points) < 2:
        return

    draw.line(points, fill=(color[0], color[1], color[2], int(alpha * 0.10)), width=max(1, int(width * 4)))
    draw.line(points, fill=(color[0], color[1], color[2], int(alpha * 0.22)), width=max(1, int(width * 2)))
    draw.line(points, fill=(color[0], color[1], color[2], alpha), width=max(1, int(width)))


def draw_title(image, style_id, text):
    draw = ImageDraw.Draw(image, "RGBA")
    box_h = int(105 * SCALE)

    draw.rounded_rectangle(
        (int(28 * SCALE), int(34 * SCALE), W - int(28 * SCALE), int(34 * SCALE) + box_h),
        radius=int(28 * SCALE),
        fill=(0, 0, 0, 80),
        outline=(120, 180, 255, 42),
        width=max(1, int(2 * SCALE)),
    )

    draw.text((int(52 * SCALE), int(54 * SCALE)), f"{style_id}. {text}", fill=(245, 248, 255, 245))
    draw.text((int(52 * SCALE), int(86 * SCALE)), "unique seed | cloud generated | approval required", fill=(145, 170, 210, 220))


def draw_spirograph_frame(frame_index, seed):
    progress = frame_index / max(1, TOTAL_FRAMES - 1)

    image = new_base(seed, progress)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer, "RGBA")

    cx, cy = W // 2, H // 2 + int(54 * SCALE)

    R = int((390 + (seed % 35)) * SCALE)
    r = int((102 + (seed % 55)) * SCALE)
    d = int((225 + ((seed // 5) % 105)) * SCALE)

    loops = 13.5
    trail_points = 1300
    draw_count = int(180 + progress * trail_points)
    angle_shift = progress * math.tau * 2.6

    points = []

    for i in range(draw_count):
        t = (i / trail_points) * math.tau * loops + angle_shift
        x = cx + (R - r) * math.cos(t) + d * math.cos(((R - r) / r) * t)
        y = cy + (R - r) * math.sin(t) - d * math.sin(((R - r) / r) * t)
        points.append((x, y))

    for pass_id in range(3):
        offset_points = []
        offset = (pass_id - 1) * int(3 * SCALE)

        for x, y in points:
            offset_points.append((x + offset, y - offset))

        hue = 0.58 + progress * 0.24 + pass_id * 0.08 + seed * 0.0007
        color = hsv_color(hue, 0.92, 1.0)
        line_glow(draw, offset_points, color, int((2.2 + pass_id) * SCALE), 160)

    ring_hue = 0.50 + progress * 0.35
    ring_color = hsv_color(ring_hue, 0.75, 1.0)

    draw.ellipse(
        (cx - R, cy - R, cx + R, cy + R),
        outline=(ring_color[0], ring_color[1], ring_color[2], 100),
        width=max(2, int(4 * SCALE)),
    )

    arm_angle = progress * math.tau * 2.6
    small_cx = cx + (R - r) * math.cos(arm_angle)
    small_cy = cy + (R - r) * math.sin(arm_angle)

    draw.ellipse(
        (small_cx - r, small_cy - r, small_cx + r, small_cy + r),
        outline=(255, 255, 255, 70),
        width=max(1, int(3 * SCALE)),
    )

    draw.line(
        (cx, cy, small_cx, small_cy),
        fill=(180, 220, 255, 45),
        width=max(1, int(2 * SCALE)),
    )

    if points:
        x, y = points[-1]
        glow_circle(layer, x, y, int(18 * SCALE), hsv_color(0.04 + progress * 0.9), 245)

        rng = make_rng(seed + frame_index // 6)
        for _ in range(26):
            a = rng.random() * math.tau
            length = rng.uniform(8, 52) * SCALE
            c = hsv_color(0.05 + rng.random() * 0.18 + progress, 0.9, 1.0)
            draw.line(
                (x, y, x + math.cos(a) * length, y + math.sin(a) * length),
                fill=(c[0], c[1], c[2], 70),
                width=1,
            )

    final = add_bloom(image, layer)
    draw_title(final, 1, "Spirograph Traces")
    return upscale(final)


def draw_lissajous_frame(frame_index, seed):
    progress = frame_index / max(1, TOTAL_FRAMES - 1)

    image = new_base(seed + 222, progress)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer, "RGBA")

    cx, cy = W // 2, H // 2 + int(60 * SCALE)

    a = 3 + (seed % 3)
    b = 4.4 + ((seed // 7) % 4) * 0.35 + progress * 2.4
    phase = progress * math.tau * 2.8 + (seed % 100) / 100

    amp_x = int(430 * SCALE)
    amp_y = int(650 * SCALE)

    for ribbon in range(5):
        points = []
        trail_len = 620
        phase_offset = ribbon * 0.13

        for i in range(trail_len):
            u = i / trail_len
            t = progress * math.tau * 3.25 + u * math.tau * 3.3 - ribbon * 0.015
            x = cx + amp_x * math.sin(a * t + phase + phase_offset)
            y = cy + amp_y * math.sin(b * t + phase_offset * 0.7)
            points.append((x, y))

        hue = 0.46 + ribbon * 0.07 + progress * 0.17
        color = hsv_color(hue, 0.9, 1.0)
        line_glow(draw, points, color, int((2.0 + ribbon * 0.4) * SCALE), 150)

    grid_color = hsv_color(0.62 + progress * 0.12, 0.5, 1.0)

    for i in range(9):
        x = int(cx - amp_x + (amp_x * 2) * i / 8)
        draw.line((x, cy - amp_y, x, cy + amp_y), fill=(grid_color[0], grid_color[1], grid_color[2], 20), width=1)

    for i in range(13):
        y = int(cy - amp_y + (amp_y * 2) * i / 12)
        draw.line((cx - amp_x, y, cx + amp_x, y), fill=(grid_color[0], grid_color[1], grid_color[2], 16), width=1)

    t_now = progress * math.tau * 3.25 + math.tau * 3.3
    x = cx + amp_x * math.sin(a * t_now + phase)
    y = cy + amp_y * math.sin(b * t_now)

    glow_circle(layer, x, y, int(22 * SCALE), hsv_color(0.88 + progress * 0.5), 245)

    final = add_bloom(image, layer)
    draw_title(final, 2, "Lissajous Curves")

    info = ImageDraw.Draw(final, "RGBA")
    info.text(
        (int(52 * SCALE), H - int(95 * SCALE)),
        f"frequency ratio morphing: {a}:{b:.2f}",
        fill=(160, 218, 255, 230),
    )

    return upscale(final)


def draw_bouncing_balls_frame(frame_index, seed):
    progress = frame_index / max(1, TOTAL_FRAMES - 1)

    image = new_base(seed + 444, progress)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer, "RGBA")

    cx, cy = W // 2, H // 2 + int(55 * SCALE)
    ring_radius = int(425 * SCALE)
    rotation = progress * math.tau * 1.9

    for k in range(5):
        rr = ring_radius + int(k * 7 * SCALE)
        color = hsv_color(0.54 + progress * 0.22 + k * 0.025, 0.75, 1.0)
        draw.ellipse(
            (cx - rr, cy - rr, cx + rr, cy + rr),
            outline=(color[0], color[1], color[2], 46),
            width=max(1, int(2 * SCALE)),
        )

    for i in range(48):
        angle = rotation + i * math.tau / 48
        inner = ring_radius - int(16 * SCALE)
        outer = ring_radius + int(18 * SCALE)

        x1 = cx + math.cos(angle) * inner
        y1 = cy + math.sin(angle) * inner
        x2 = cx + math.cos(angle) * outer
        y2 = cy + math.sin(angle) * outer

        col = hsv_color(i / 48 + progress * 0.2, 0.7, 1.0)
        draw.line((x1, y1, x2, y2), fill=(col[0], col[1], col[2], 55), width=1)

    ball_count = 10

    for i in range(ball_count):
        phase = ((seed + i * 119) % 1000) / 1000 * math.tau
        speed_x = 1.15 + (i % 4) * 0.25
        speed_y = 1.36 + (i % 5) * 0.21
        color = hsv_color(i / ball_count + progress * 0.38, 0.92, 1.0)
        radius = int((13 + i * 1.4) * SCALE)

        trail = []

        for j in range(26):
            p = max(0, progress - j / TOTAL_FRAMES * 3.5)

            x0 = math.sin(p * math.tau * speed_x * 3.4 + phase)
            y0 = math.sin(p * math.tau * speed_y * 3.4 + phase * 0.73)

            x = x0 * ring_radius * 0.74
            y = y0 * ring_radius * 0.74

            rot_x = x * math.cos(rotation) - y * math.sin(rotation)
            rot_y = x * math.sin(rotation) + y * math.cos(rotation)

            trail.append((cx + rot_x, cy + rot_y))

        for j in range(1, len(trail)):
            alpha = int(105 * (1 - j / len(trail)))
            width = max(1, int((radius * 0.75) * (1 - j / len(trail))))
            draw.line(
                (trail[j - 1][0], trail[j - 1][1], trail[j][0], trail[j][1]),
                fill=(color[0], color[1], color[2], alpha),
                width=width,
            )

        px, py = trail[0]

        impact = (
            abs(math.sin(progress * math.tau * speed_x * 3.4 + phase)) > 0.982
            or abs(math.sin(progress * math.tau * speed_y * 3.4 + phase * 0.73)) > 0.982
        )

        if impact:
            draw.ellipse(
                (px - radius * 4, py - radius * 4, px + radius * 4, py + radius * 4),
                outline=(color[0], color[1], color[2], 170),
                width=max(2, int(3 * SCALE)),
            )
            draw.text((px + radius * 2.5, py - radius * 3.2), "note", fill=(255, 255, 255, 220))

        glow_circle(layer, px, py, radius, color, 245)

    final = add_bloom(image, layer)
    draw_title(final, 3, "Bouncing Balls in a Spinning Ring")
    return upscale(final)


def draw_orbit_trails_frame(frame_index, seed):
    progress = frame_index / max(1, TOTAL_FRAMES - 1)

    image = new_base(seed + 666, progress)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer, "RGBA")

    cx, cy = W // 2, H // 2 + int(55 * SCALE)

    dot_count = 42
    trail_steps = 86

    for r in range(8):
        radius = int((18 + r * 13 + math.sin(progress * math.tau * 2) * 3) * SCALE)
        col = hsv_color(0.62 + r * 0.04 + progress * 0.25, 0.8, 1.0)
        draw.ellipse(
            (cx - radius, cy - radius, cx + radius, cy + radius),
            outline=(col[0], col[1], col[2], 55),
            width=max(1, int(2 * SCALE)),
        )

    for i in range(dot_count):
        base_radius = int((78 + i * 10.2) * SCALE)
        speed = 0.38 + i * 0.018
        phase = (i * 0.6180339887 + seed * 0.0008) * math.tau
        tilt = 0.76 + 0.34 * math.sin(i * 1.7)
        wobble = 0.22 * math.sin(progress * math.tau * 2.4 + i)

        previous = None

        for j in range(trail_steps):
            age = j / trail_steps
            t = progress * math.tau * speed * 6.4 - age * 1.55 + phase
            r = base_radius + int(26 * SCALE) * math.sin(t * 2.3 + i)

            x = cx + r * math.cos(t) + int(44 * SCALE) * math.sin(t * 2.0 + wobble)
            y = cy + r * math.sin(t) * tilt + int(28 * SCALE) * math.cos(t * 1.7)

            color = hsv_color(i / dot_count + progress * 0.25, 0.86, 1.0)
            alpha = int(150 * (1 - age) ** 1.45)
            width = max(1, int(3.8 * SCALE * (1 - age)))

            if previous:
                draw.line(
                    (previous[0], previous[1], x, y),
                    fill=(color[0], color[1], color[2], alpha),
                    width=width,
                )

            previous = (x, y)

        t = progress * math.tau * speed * 6.4 + phase
        r = base_radius + int(26 * SCALE) * math.sin(t * 2.3 + i)

        x = cx + r * math.cos(t) + int(44 * SCALE) * math.sin(t * 2.0 + wobble)
        y = cy + r * math.sin(t) * tilt + int(28 * SCALE) * math.cos(t * 1.7)

        glow_circle(layer, x, y, int(6.6 * SCALE), hsv_color(i / dot_count + progress * 0.25), 235)

    final = add_bloom(image, layer)
    draw_title(final, 4, "Orbit Trails")
    return upscale(final)


def frame_for_style(style, frame_index, seed):
    if style == 1:
        return draw_spirograph_frame(frame_index, seed)
    if style == 2:
        return draw_lissajous_frame(frame_index, seed)
    if style == 3:
        return draw_bouncing_balls_frame(frame_index, seed)
    if style == 4:
        return draw_orbit_trails_frame(frame_index, seed)

    fail("Blocked or unknown style requested")


def write_video_mp4(style, seed, output_path):
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()

    command = [
        ffmpeg,
        "-y",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-s",
        f"{WIDTH}x{HEIGHT}",
        "-pix_fmt",
        "rgb24",
        "-r",
        str(FPS),
        "-i",
        "-",
        "-an",
        "-vcodec",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        "medium",
        "-crf",
        "18",
        "-movflags",
        "+faststart",
        str(output_path),
    ]

    process = subprocess.Popen(command, stdin=subprocess.PIPE)

    started = time.time()

    for frame_index in range(TOTAL_FRAMES):
        frame = frame_for_style(style, frame_index, seed)
        arr = np.asarray(frame, dtype=np.uint8)
        process.stdin.write(arr.tobytes())

        if frame_index % 60 == 0:
            print(f"Rendered frame {frame_index}/{TOTAL_FRAMES}")

    process.stdin.close()
    return_code = process.wait()

    if return_code != 0:
        fail(f"ffmpeg failed with exit code {return_code}")

    elapsed = time.time() - started
    print(f"OK: Rendered {TOTAL_FRAMES} frames in {elapsed:.1f} seconds")


def sha256_file(path):
    hasher = hashlib.sha256()

    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            hasher.update(chunk)

    return hasher.hexdigest()


def update_pending(style, seed, video_path, video_hash):
    pending = {
        "pending": {
            "status": "generated_waiting_for_audio_step",
            "style": style,
            "style_name": STYLE_NAMES[style],
            "seed": seed,
            "video_path": str(video_path.relative_to(ROOT)),
            "video_sha256": video_hash,
            "created_at_unix": int(time.time()),
            "upload_allowed": False,
            "reason_upload_blocked": "Visual preview only. Telegram approval and YouTube upload do not exist yet."
        }
    }

    save_json(PENDING_PATH, pending)
    print("OK: state/pending.json records this preview as not uploadable.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--style", type=int, default=None, help="Optional style number. Only 1, 2, 3, 4 are allowed.")
    parser.add_argument("--seed", type=int, default=None, help="Optional integer seed.")
    parser.add_argument("--output", default="out/test.mp4")

    args = parser.parse_args()

    ensure_safety_policy()
    ensure_pending_allows_preview_replacement()

    style = choose_next_style(args.style)
    seed = args.seed if args.seed is not None else int(time.time()) % 1_000_000_000

    if style == 5:
        fail("Style 5 is blocked.")

    if style not in ALLOWED_STYLES:
        fail("Only styles 1, 2, 3, 4 are allowed.")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    output_path = ROOT / args.output

    print(f"Generating upgraded video: {STYLE_NAMES[style]}")
    print(f"Style number: {style}")
    print(f"Seed: {seed}")
    print(f"Output: {output_path.relative_to(ROOT)}")
    print("Upload allowed: NO")

    write_video_mp4(style, seed, output_path)

    video_hash = sha256_file(output_path)
    print(f"OK: Video SHA256: {video_hash}")

    update_pending(style, seed, output_path, video_hash)

    print("")
    print("UPGRADED VIDEO GENERATED")
    print("File: out/test.mp4")
    print("This file is still silent. Sound effects come next.")
    print("No upload code exists yet.")


if __name__ == "__main__":
    main()
