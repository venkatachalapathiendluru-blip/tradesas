#!/bin/bash
# Stop all trading assistant services
echo "Stopping Trading Assistant..."
pkill -f "manage.py runserver" 2>/dev/null && echo "  ✅ Django stopped" || echo "  Django wasn't running"
pkill -f "run_fastapi.py"      2>/dev/null && echo "  ✅ FastAPI stopped" || echo "  FastAPI wasn't running"
pkill -f "vite"                2>/dev/null && echo "  ✅ Vite stopped" || echo "  Vite wasn't running"
echo "Done."
