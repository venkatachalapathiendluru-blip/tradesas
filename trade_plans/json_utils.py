# trade_plans/json_utils.py
"""
JSON utilities for handling date serialization
"""

import json
from datetime import date, datetime
from decimal import Decimal


class DateTimeEncoder(json.JSONEncoder):
    """
    Custom JSON encoder that handles date, datetime, and Decimal objects
    """
    def default(self, obj):
        if isinstance(obj, (date, datetime)):
            return obj.isoformat()
        if isinstance(obj, Decimal):
            return float(obj)
        return super().default(obj)


def sanitize_for_json(data):
    """
    Recursively convert date/datetime objects to strings in a dict/list
    """
    if isinstance(data, dict):
        return {key: sanitize_for_json(value) for key, value in data.items()}
    elif isinstance(data, list):
        return [sanitize_for_json(item) for item in data]
    elif isinstance(data, (date, datetime)):
        return data.isoformat()
    elif isinstance(data, Decimal):
        return float(data)
    else:
        return data
