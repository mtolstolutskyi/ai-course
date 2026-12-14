import os

import uvicorn
from dotenv import load_dotenv

from .settings import ROOT


def main() -> None:
    load_dotenv(ROOT / ".env")
    uvicorn.run("app.main:build", factory=True, host=os.getenv("HOST", "127.0.0.1"),
                proxy_headers=True, forwarded_allow_ips="*",
                port=int(os.getenv("PORT", "8000")), reload=False, access_log=False)


if __name__ == "__main__":
    main()
