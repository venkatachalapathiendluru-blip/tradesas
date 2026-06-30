#!/usr/bin/env python
"""
Launch the FastAPI server on port 8003.
Run from the project root: .venv/bin/python run_fastapi.py
"""

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "fastapi_app.main:app",
        host="0.0.0.0",
        port=8003,
        reload=False,
        log_level="info",
        access_log=True,
    )
