from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[1]

REQUIRED_FILES = [
    ".gitignore",
    "config/safety_policy.json",
    "state/history.json",
    "state/pending.json",
]

REQUIRED_GITIGNORE_LINES = [
    ".env",
    ".env.*",
    "secrets/",
    "credentials/",
    "token.json",
    "client_secret*.json",
    "oauth*.json",
    "*.pem",
    "*.key",
    "out/",
    "*.mp4",
    "*.wav",
    "*.log",
    "logs/",
    "telegram_updates.json",
    "youtube_response.json",
]

REQUIRED_POLICY_TRUE = [
    "fail_closed",
    "never_upload_without_approval",
    "first_cloud_run_dry_run",
    "reject_means_no_upload",
    "regenerate_means_no_upload",
    "timeout_means_no_upload",
    "error_means_no_upload",
    "require_video_hash_match",
    "require_matching_run_id",
    "require_matching_nonce",
    "require_matching_telegram_user",
    "require_matching_telegram_chat",
    "secrets_must_exist_only_in_github_secrets",
    "never_print_secrets",
]

SECRET_WORDS_THAT_MUST_NOT_APPEAR_IN_PUBLIC_JSON = [
    "TELEGRAM_BOT_TOKEN",
    "GOOGLE_CLIENT_SECRET",
    "GOOGLE_REFRESH_TOKEN",
    "YOUTUBE_REFRESH_TOKEN",
    "client_secret",
    "refresh_token",
    "bot_token",
    "AIza",
]


def fail(message):
    print(f"SAFETY CHECK FAILED: {message}")
    sys.exit(1)


def ok(message):
    print(f"OK: {message}")


def read_json(relative_path):
    path = ROOT / relative_path
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        fail(f"{relative_path} is not valid JSON: {exc}")


def check_required_files():
    for relative_path in REQUIRED_FILES:
        if not (ROOT / relative_path).exists():
            fail(f"Missing required file: {relative_path}")
    ok("Required files exist")


def check_gitignore():
    text = (ROOT / ".gitignore").read_text(encoding="utf-8")

    for line in REQUIRED_GITIGNORE_LINES:
        if line not in text:
            fail(f".gitignore is missing: {line}")

    ok(".gitignore blocks secrets, videos, audio and risky logs")


def check_safety_policy():
    policy = read_json("config/safety_policy.json")

    for key in REQUIRED_POLICY_TRUE:
        if policy.get(key) is not True:
            fail(f"config/safety_policy.json must set {key} to true")

    if policy.get("first_youtube_upload_visibility") != "private":
        fail("first_youtube_upload_visibility must be private")

    if policy.get("allowed_styles") != [1, 2, 3, 4]:
        fail("allowed_styles must be [1, 2, 3, 4]")

    if policy.get("blocked_styles") != [5]:
        fail("blocked_styles must be [5]")

    if policy.get("approval_timeout_minutes") != 180:
        fail("approval_timeout_minutes must be 180")

    ok("Safety policy is fail-closed and blocks Style 5")


def check_state_files():
    history = read_json("state/history.json")
    pending = read_json("state/pending.json")

    if history != {"videos": []}:
        fail("state/history.json must start as {\"videos\": []}")

    if pending != {"pending": None}:
        fail("state/pending.json must start as {\"pending\": null}")

    ok("State files are clean")


def check_no_secret_words():
    files_to_scan = [
        "config/safety_policy.json",
        "state/history.json",
        "state/pending.json",
    ]

    for relative_path in files_to_scan:
        text = (ROOT / relative_path).read_text(encoding="utf-8")
        for secret_word in SECRET_WORDS_THAT_MUST_NOT_APPEAR_IN_PUBLIC_JSON:
            if secret_word in text:
                fail(f"Possible secret word found in {relative_path}: {secret_word}")

    ok("No obvious secret values are stored in public JSON files")


def main():
    print("Running Step 1 safety check...")
    check_required_files()
    check_gitignore()
    check_safety_policy()
    check_state_files()
    check_no_secret_words()
    print("")
    print("VALIDATION PASSED")
    print("Safe to continue to Step 2.")


if __name__ == "__main__":
    main()
