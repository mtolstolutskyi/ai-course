import os

import uvicorn


def main() -> None:
    uvicorn.run("app.main:build", factory=True, host=os.getenv("HOST", "127.0.0.1"),
                port=int(os.getenv("PORT", "8000")), reload=False, access_log=False)


if __name__ == "__main__":
    main()
