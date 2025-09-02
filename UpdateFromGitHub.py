import os
import stat
import time
import zipfile
import argparse
import shutil
import tempfile
import requests
from dotenv import load_dotenv

# --- Parse command-line arguments ---
parser = argparse.ArgumentParser(description="Download and update GitHub repo to a local folder (with overwrite)")
parser.add_argument("--user", required=True, help="GitHub username")
parser.add_argument("--repo", required=True, help="Repository name")
parser.add_argument("--branch", help="Branch name (optional, will use default branch if not specified)")
parser.add_argument("--output", required=True, help="Target folder to extract and overwrite files into")
args = parser.parse_args()

# --- Load GITHUB_TOKEN from .env ---
env_path = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'AccountSecrets', 'config_github.env'))
load_dotenv(env_path)
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
if not GITHUB_TOKEN:
    print("❌ Failed to load GITHUB_TOKEN from .env")
    raise SystemExit(1)

HEADERS = {"Authorization": f"token {GITHUB_TOKEN}", "Accept": "application/vnd.github.v3+json"}
USER, REPO, OUTPUT_FOLDER = args.user, args.repo, args.output

# --- Determine branch (if not provided) ---
if args.branch:
    BRANCH = args.branch
else:
    print("🔍 No branch specified. Fetching default branch from GitHub...")
    repo_api_url = f"https://api.github.com/repos/{USER}/{REPO}"
    try:
        resp = requests.get(repo_api_url, headers=HEADERS, timeout=10)
        resp.raise_for_status()
        BRANCH = resp.json()["default_branch"]
        print(f"📌 Default branch: {BRANCH}")
    except Exception as e:
        print(f"❌ Failed to get default branch: {e}")
        raise SystemExit(1)

ZIP_URL = f"https://github.com/{USER}/{REPO}/archive/refs/heads/{BRANCH}.zip"
API_URL = f"https://api.github.com/repos/{USER}/{REPO}/branches/{BRANCH}"
SHA_FILE = os.path.join(OUTPUT_FOLDER, ".last_sha")

print("🔍 Checking latest commit SHA from GitHub...")
try:
    resp = requests.get(API_URL, headers=HEADERS, timeout=10)
    resp.raise_for_status()
    latest_sha = resp.json()["commit"]["sha"]
    print(f"🔧 Latest commit SHA: {latest_sha}")
except Exception as e:
    print(f"❌ Failed to fetch SHA: {e}")
    raise SystemExit(1)

# --- Compare local SHA ---
local_sha = ""
if os.path.exists(SHA_FILE):
    with open(SHA_FILE, "r", encoding="utf-8") as f:
        local_sha = f.read().strip()

if latest_sha == local_sha:
    print("✅ Already up to date. No download needed.")
    raise SystemExit(0)

# ---------- Helpers ----------
def robust_rmtree(path: str, retries: int = 6, wait: float = 0.5):
    """Remove a directory tree on Windows even if files are read-only or briefly locked."""
    def onerror(func, p, exc_info):
        try:
            os.chmod(p, stat.S_IWRITE)  # clear read-only
        except Exception:
            pass
        try:
            func(p)
        except Exception:
            pass

    last_err = None
    for i in range(retries):
        try:
            shutil.rmtree(path, onerror=onerror)
            return
        except OSError as e:
            last_err = e
            time.sleep(wait)
    # one last attempt: rename then delete (helps against scanners)
    try:
        tomb = f"{path}.__delete_me__{int(time.time())}"
        os.replace(path, tomb)
        shutil.rmtree(tomb, onerror=onerror)
        return
    except Exception as e:
        last_err = e
    raise last_err

def safe_extract(zf: zipfile.ZipFile, dest: str):
    """Prevent zip-slip and extract all."""
    for member in zf.infolist():
        # Normalize and block traversal
        extracted_path = os.path.normpath(os.path.join(dest, member.filename))
        if not extracted_path.startswith(os.path.abspath(dest)):
            raise RuntimeError(f"Unsafe path in zip: {member.filename}")
    zf.extractall(dest)

# ---------- Work ----------
os.makedirs(OUTPUT_FOLDER, exist_ok=True)

temp_extract_folder = tempfile.mkdtemp(prefix="github_extract_")
zip_path = os.path.join(temp_extract_folder, "repo.zip")

try:
    print("⬇️ New version detected. Downloading ZIP...")
    with requests.get(ZIP_URL, headers=HEADERS, timeout=60, stream=True) as r:
        r.raise_for_status()
        with open(zip_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 512):
                if chunk:
                    f.write(chunk)

    print("🧩 Extracting ZIP...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        safe_extract(zf, temp_extract_folder)

    extracted_folder_name = os.path.join(temp_extract_folder, f"{REPO}-{BRANCH}")
    if not os.path.isdir(extracted_folder_name):
        raise RuntimeError(f"Extracted folder not found: {extracted_folder_name}")

    print(f"📂 Copying contents from {extracted_folder_name} to {OUTPUT_FOLDER} (overwrite enabled)...")
    # Merge/overwrite
    for root, dirs, files in os.walk(extracted_folder_name):
        rel = os.path.relpath(root, extracted_folder_name)
        target_dir = os.path.join(OUTPUT_FOLDER, rel) if rel != "." else OUTPUT_FOLDER
        os.makedirs(target_dir, exist_ok=True)
        for d in dirs:
            os.makedirs(os.path.join(target_dir, d), exist_ok=True)
        for file in files:
            src = os.path.join(root, file)
            dst = os.path.join(target_dir, file)
            shutil.copy2(src, dst)

    # Save SHA only after successful copy
    with open(SHA_FILE, "w", encoding="utf-8") as f:
        f.write(latest_sha)

    print("🎉 Update completed successfully.")
    exit_code = 0

except Exception as e:
    print(f"❌ Update failed: {e}")
    exit_code = 1

finally:
    # Best-effort cleanup
    try:
        if os.path.exists(temp_extract_folder):
            robust_rmtree(temp_extract_folder)
    except Exception as e:
        print(f"⚠️ Cleanup warning: {e}")

    # Also try to remove zip if left behind
    try:
        if os.path.exists(zip_path):
            os.remove(zip_path)
    except Exception:
        pass

raise SystemExit(exit_code)
