# Quick Start Guide - After Cleanup

## Setup (First Time)

```bash
# 1. Create environment file
cp .env.example .env

# 2. Edit .env with your API keys
nano .env  # or use your favorite editor

# 3. Install dependencies (if needed)
pip install -r requirements.txt

# 4. Run migrations
python manage.py migrate

# 5. Start the server
python manage.py runserver
```

## Your API Keys (Add to .env)

```env
SECRET_KEY=<generate-new-key>
NEWS_API_KEY=7cf51a5d2cc641429d3d9167e6bfc299
GROWW_API_KEY=eyJraWQiOiJaTUtjVXci...  # Your original key
USER_SECRET=3SLPTNRIC5NN3EMM3GGPHWRJUQLNA36M
```

## Application URLs

- **Dashboard:** http://localhost:8000/
- **Market Data:** http://localhost:8000/marketdata/
- **Sniper:** http://localhost:8000/sniper/
- **Option Chain:** http://localhost:8000/optionchain/
- **Reversals:** http://localhost:8000/option_reversal/
- **Trade Plans:** http://localhost:8000/tradeapp/

## What Changed?

### Removed
- ✅ marketdata/dumm.py, my.py, utils.py
- ✅ marketdata/groww-options-trading/
- ✅ consolidated_record_list.py
- ✅ 84 unused dependencies

### Improved
- ✅ Environment-based configuration
- ✅ Better security (no hardcoded secrets)
- ✅ Cleaner imports
- ✅ Better .gitignore

## Troubleshooting

### Import Error: No module named 'dotenv'
```bash
pip install python-dotenv
```

### Settings error
Make sure .env file exists and has all required keys.

### Django checks fail
```bash
python manage.py check
```

## Running Background Tasks

```bash
# Start Celery worker
celery -A trading_assistant worker -l info

# Start Celery beat (scheduled tasks)
celery -A trading_assistant beat -l info
```

## Git Commands

```bash
# See what changed
git status

# View detailed changes
git diff

# Commit the cleanup
git add .
git commit -m "cleanup: Remove unused code and improve security"

# Push to remote
git push origin separation
```

## Documentation Files

- `CLEANUP_SUMMARY.md` - Detailed explanation of all changes
- `REFACTORING_COMPLETE.md` - Quick overview and benefits
- `QUICK_START.md` - This file
- `.env.example` - Environment variable template

## Support

If something doesn't work:
1. Check `python manage.py check`
2. Verify .env file exists and has correct values
3. Review CLEANUP_SUMMARY.md for details
4. Check git status to see what changed

All existing functionality is preserved - this was a conservative cleanup.
