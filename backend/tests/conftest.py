import os
import sys
from pathlib import Path

# Ensure `app` package is importable and tests load project .env
BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv

load_dotenv(BACKEND_DIR.parent / ".env")
# pytest 启动 lifespan 时不要自动续跑库里遗留的真实任务，避免误消耗云端额度
os.environ["RESUME_INCOMPLETE_JOBS"] = "false"
