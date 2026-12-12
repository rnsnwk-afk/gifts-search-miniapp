"""Test defaults: the tests must not depend on a real .env (it holds secrets and never goes to git)."""
import os

for key, value in {
    "BOT_TOKEN": "1:TEST", "CHAT_ID": "-1002222222222", "NFT_CHAT_ID": "-1002", "ADMIN_IDS": "111111111",
    "API_ID": "1", "API_HASH": "0" * 32, "SEE_TOKEN": "test", "TONCENTER_API_KEY": "test",
    "USER_API_ID": "1", "USER_API_HASH": "0" * 32, "USER_SESSION": "test-user", "MINIAPP_URL": "https://example.com",
}.items():
    os.environ.setdefault(key, value)

# The Mini App API tests need the static folder to exist; the real build (miniapp-site/dist) is not committed.
from pathlib import Path

_dist = Path(__file__).resolve().parent / "miniapp-site" / "dist"
if not _dist.exists():
    (_dist / "assets").mkdir(parents=True)
    (_dist / "index.html").write_text("<!doctype html><title>test</title>", encoding="utf-8")
