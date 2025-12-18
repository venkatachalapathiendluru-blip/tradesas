#!/bin/bash
# Option Buyer Safety System - Quick Setup Script

echo "🚀 Setting up Option Buyer Safety System..."
echo "=============================================="

# Activate virtual environment
echo "📦 Activating virtual environment..."
source env/bin/activate

# Install dependencies
echo "📥 Installing dependencies..."
pip install pandas numpy djangorestframework requests --quiet

# Add REST framework to settings (manual step reminder)
echo ""
echo "⚠️  MANUAL STEP REQUIRED:"
echo "Add 'rest_framework' to INSTALLED_APPS in trading_assistant/settings.py"
echo ""
read -p "Press Enter after you've added it..."

# Run migrations
echo "🗄️  Creating database tables..."
python manage.py makemigrations marketdata
python manage.py migrate

# Update URLs (manual step reminder)
echo ""
echo "⚠️  MANUAL STEP REQUIRED:"
echo "Add this line to trading_assistant/urls.py:"
echo "    path('api/', include('marketdata.api_urls')),"
echo ""
read -p "Press Enter after you've added it..."

# Add view for safety dashboard (manual step reminder)
echo ""
echo "⚠️  MANUAL STEP REQUIRED:"
echo "Add this to marketdata/views.py:"
echo ""
echo "def safety_dashboard(request):"
echo "    return render(request, 'marketdata/safety_dashboard.html')"
echo ""
echo "And add to marketdata/urls.py:"
echo "    path('safety/', safety_dashboard, name='safety_dashboard'),"
echo ""
read -p "Press Enter after you've added it..."

# Test the setup
echo ""
echo "🧪 Testing setup..."
python manage.py check

# Run test update command
echo ""
echo "🔄 Testing update command..."
echo "This will attempt to fetch data from NSE (may fail if market is closed)"
python manage.py update_safety_indicators --index=NIFTY --verbose

echo ""
echo "✅ Setup complete!"
echo ""
echo "Next steps:"
echo "1. Start server: python manage.py runserver"
echo "2. Visit safety dashboard: http://127.0.0.1:8000/marketdata/safety/"
echo "3. Test API: curl http://127.0.0.1:8000/api/safety-dashboard/?index=NIFTY"
echo ""
echo "📚 Read OPTION_BUYER_SAFETY_SYSTEM.md for full documentation"
echo ""
