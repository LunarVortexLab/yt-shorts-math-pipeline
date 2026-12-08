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


def ensure_pending_is_clear():
    if not PENDING_PATH.exists():
        fail("Missing state/pending.json")

    pending = load_json(PENDING_PATH)
    if pending.get("pending") is not None:
        fail("A previous video is still pending. Refusing to generate a new one.")

    print("OK: No pending video is waiting for approval.")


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


def dark_background(draw, rng):
    draw.rectangle((0, 0, WIDTH, HEIGHT), fill=(3, 5, 14))
    for i in range(80):
        x = rng.randint(0, WIDTH - 1)
        y = rng.randint(0, HEIGHT - 1)
        brightness = rng.randint(18, 60)
        draw.point((x, y), fill=(brightness, brightness, brightness + 20))


def glow_circle(layer, x, y, radius, color, alpha=220):
    draw = ImageDraw.Draw(layer, "RGBA")
    for scale, a in [(4.0, 28), (2.4, 48), (1.5, 80), (1.0, alpha)]:
        r = radius * scale
        draw.ellipse(
            (x - r, y - r, x + r, y + r),
            fill=(color[0], color[1], color[2], a),
        )


def draw_center_title(draw, text, style_id):
    label = f"{style_id}. {text}"
    draw.text((54, 64), label, fill=(235, 242, 255))
    draw.text((54, 104), "Original procedural math animation", fill=(120, 145, 180))


def draw_spirograph_frame(frame_index, seed):
    rng = make_rng(seed)
    image = Image.new("RGB", (WIDTH, HEIGHT), (3, 5, 14))
    draw = ImageDraw.Draw(image)
    dark_background(draw, rng)

    cx, cy = WIDTH // 2, HEIGHT // 2 + 70
    base_radius = 360
    inner_radius = 128 + (seed % 50)
    d = 210 + (seed % 80)

    progress = frame_index / max(1, TOTAL_FRAMES - 1)
    angle_shift = progress * math.tau * 2.0
    points = []

    trail_points = 720
    draw_count = int(80 + progress * trail_points)

    for i in range(draw_count):
        t = (i / trail_points) * math.tau * 9.0 + angle_shift
        x = cx + (base_radius - inner_radius) * math.cos(t) + d * math.cos(((base_radius - inner_radius) / inner_radius) * t)
        y = cy + (base_radius - inner_radius) * math.sin(t) - d * math.sin(((base_radius - inner_radius) / inner_radius) * t)
        points.append((x, y))

    layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    layer_draw = ImageDraw.Draw(layer, "RGBA")

    for i in range(1, len(points)):
        fade = i / len(points)
        color = hsv_color(0.65 + fade * 0.9 + seed * 0.001, 0.9, 1.0)
        alpha = int(40 + 200 * fade)
        width = int(2 + 5 * fade)
        layer_draw.line(
            (points[i - 1][0], points[i - 1][1], points[i][0], points[i][1]),
            fill=(color[0], color[1], color[2], alpha),
            width=width,
        )

    ring_color = hsv_color(0.55 + progress * 0.2)
    layer_draw.ellipse(
        (cx - base_radius, cy - base_radius, cx + base_radius, cy + base_radius),
        outline=(ring_color[0], ring_color[1], ring_color[2], 90),
        width=5,
    )

    if points:
        x, y = points[-1]
        glow_circle(layer, x, y, 18, hsv_color(0.05 + progress))

    layer = layer.filter(ImageFilter.GaussianBlur(radius=0.35))
    image = Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")
    draw = ImageDraw.Draw(image)
    draw_center_title(draw, "Spirograph Traces", 1)
    return image


def draw_lissajous_frame(frame_index, seed):
    rng = make_rng(seed)
    image = Image.new("RGB", (WIDTH, HEIGHT), (2, 4, 16))
    draw = ImageDraw.Draw(image)
    dark_background(draw, rng)

    cx, cy = WIDTH // 2, HEIGHT // 2 + 80
    progress = frame_index / max(1, TOTAL_FRAMES - 1)

    a = 3 + (seed % 3)
    b_start = 4 + ((seed // 7) % 3)
    b = b_start + progress * 1.6
    phase = progress * math.tau * 2.5 + (seed % 100) / 100

    amp_x = 405
    amp_y = 590
    trail_len = 620
    points = []

    for i in range(trail_len):
        u = i / trail_len
        t = progress * math.tau * 3.0 + u * math.tau * 3.2
        x = cx + amp_x * math.sin(a * t + phase)
        y = cy + amp_y * math.sin(b * t)
        points.append((x, y, u))

    layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    layer_draw = ImageDraw.Draw(layer, "RGBA")

    for i in range(1, len(points)):
        fade = i / len(points)
        color = hsv_color(0.48 + fade * 0.32 + progress * 0.15, 0.85, 1.0)
        alpha = int(18 + 220 * fade)
        width = int(2 + 6 * fade)
        layer_draw.line(
            (points[i - 1][0], points[i - 1][1], points[i][0], points[i][1]),
            fill=(color[0], color[1], color[2], alpha),
            width=width,
        )

    x, y, _ = points[-1]
    glow_circle(layer, x, y, 20, hsv_color(0.86 + progress * 0.4))

    image = Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")
    draw = ImageDraw.Draw(image)
    draw_center_title(draw, "Lissajous Curves", 2)

    ratio_text = f"ratio {a}:{b:.2f}"
    draw.text((54, HEIGHT - 110), ratio_text, fill=(160, 210, 255))
    return image


def draw_bouncing_balls_frame(frame_index, seed):
    rng = make_rng(seed)
    image = Image.new("RGB", (WIDTH, HEIGHT), (2, 3, 12))
    draw = ImageDraw.Draw(image)
    dark_background(draw, rng)

    cx, cy = WIDTH // 2, HEIGHT // 2 + 70
    ring_radius = 410
    progress = frame_index / max(1, TOTAL_FRAMES - 1)
    rotation = progress * math.tau * 1.7

    layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    layer_draw = ImageDraw.Draw(layer, "RGBA")

    for k in range(3):
        rr = ring_radius + k * 8
        color = hsv_color(0.56 + k * 0.05 + progress * 0.2)
        layer_draw.ellipse(
            (cx - rr, cy - rr, cx + rr, cy + rr),
            outline=(color[0], color[1], color[2], 60),
            width=3,
        )

    for i in range(7):
        local_seed = seed + i * 97
        phase = (local_seed % 1000) / 1000 * math.tau
        speed_x = 1.1 + (i % 3) * 0.33
        speed_y = 1.4 + (i % 4) * 0.27

        x0 = math.sin(progress * math.tau * speed_x * 3.3 + phase)
        y0 = math.sin(progress * math.tau * speed_y * 3.3 + phase * 0.7)

        x = x0 * ring_radius * 0.72
        y = y0 * ring_radius * 0.72

        rot_x = x * math.cos(rotation) - y * math.sin(rotation)
        rot_y = x * math.sin(rotation) + y * math.cos(rotation)

        px = cx + rot_x
        py = cy + rot_y

        distance = math.sqrt(rot_x * rot_x + rot_y * rot_y)
        impact = abs(distance - ring_radius * 0.72) < 7 or abs(x0) > 0.985 or abs(y0) > 0.985

        color = hsv_color(i / 7 + progress * 0.35, 0.9, 1.0)
        radius = 18 + i * 2

        if impact:
            layer_draw.ellipse(
                (px - radius * 3, py - radius * 3, px + radius * 3, py + radius * 3),
                outline=(color[0], color[1], color[2], 150),
                width=4,
            )
            layer_draw.text((px + 26, py - 34), "♪", fill=(color[0], color[1], color[2], 210))

        glow_circle(layer, px, py, radius, color, alpha=230)

    image = Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")
    draw = ImageDraw.Draw(image)
    draw_center_title(draw, "Bouncing Balls in a Spinning Ring", 3)
    return image


def draw_orbit_trails_frame(frame_index, seed):
    rng = make_rng(seed)
    image = Image.new("RGB", (WIDTH, HEIGHT), (1, 3, 12))
    draw = ImageDraw.Draw(image)
    dark_background(draw, rng)

    cx, cy = WIDTH // 2, HEIGHT // 2 + 65
    progress = frame_index / max(1, TOTAL_FRAMES - 1)

    layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    layer_draw = ImageDraw.Draw(layer, "RGBA")

    dot_count = 28
    trail_steps = 90

    for i in range(dot_count):
        radius = 100 + i * 13
        speed = 0.45 + i * 0.035
        phase = (i * 0.618 + seed * 0.001) * math.tau
        wobble = 0.18 * math.sin(progress * math.tau * 2 + i)

        previous = None
        for j in range(trail_steps):
            age = j / trail_steps
            t = progress * math.tau * speed * 4 - age * 0.9 + phase
            x = cx + radius * math.cos(t) + 60 * math.sin(t * 2.0 + wobble)
            y = cy + radius * math.sin(t * 1.4 + wobble) * 1.35
            color = hsv_color(i / dot_count + progress * 0.2, 0.78, 1.0)
            alpha = int(8 + 145 * (1 - age))
            width = max(1, int(4 * (1 - age)))

            if previous:
                layer_draw.line(
                    (previous[0], previous[1], x, y),
                    fill=(color[0], color[1], color[2], alpha),
                    width=width,
                )

            previous = (x, y)

        t = progress * math.tau * speed * 4 + phase
        x = cx + radius * math.cos(t) + 60 * math.sin(t * 2.0 + wobble)
        y = cy + radius * math.sin(t * 1.4 + wobble) * 1.35
        glow_circle(layer, x, y, 7, hsv_color(i / dot_count + progress * 0.2), alpha=230)

    image = Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")
    draw = ImageDraw.Draw(image)
    draw_center_title(draw, "Orbit Trails", 4)
    return image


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
        "20",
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
            "reason_upload_blocked": "Step 2 creates silent preview only. Telegram approval and YouTube upload do not exist yet."
        }
    }
    save_json(PENDING_PATH, pending)
    print("OK: state/pending.json records this generated preview as not uploadable.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--style", type=int, default=None, help="Optional style number. Only 1, 2, 3, 4 are allowed.")
    parser.add_argument("--seed", type=int, default=None, help="Optional integer seed.")
    parser.add_argument("--output", default="out/test.mp4")
    args = parser.parse_args()

    ensure_safety_policy()
    ensure_pending_is_clear()

    style = choose_next_style(args.style)
    seed = args.seed if args.seed is not None else int(time.time()) % 1_000_000_000

    if style == 5:
        fail("Style 5 is blocked.")
    if style not in ALLOWED_STYLES:
        fail("Only styles 1, 2, 3, 4 are allowed.")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    output_path = ROOT / args.output

    print(f"Generating video: {STYLE_NAMES[style]}")
    print(f"Style number: {style}")
    print(f"Seed: {seed}")
    print(f"Output: {output_path.relative_to(ROOT)}")
    print("Upload allowed: NO")

    write_video_mp4(style, seed, output_path)

    video_hash = sha256_file(output_path)
    print(f"OK: Video SHA256: {video_hash}")

    update_pending(style, seed, output_path, video_hash)

    print("")
    print("VIDEO GENERATED")
    print("File: out/test.mp4")
    print("This file is silent for now. Audio comes in Step 3.")
    print("No upload code exists yet.")


if __name__ == "__main__":
    main()
