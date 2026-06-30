# Import all plugins so they auto-register with the registry on import
from strategy.plugins.orb import OpeningRangeBreakoutStrategy  # noqa: F401
from strategy.plugins.vwap_cross import VWAPCrossStrategy       # noqa: F401
from strategy.plugins.option_buying import OptionBuyingStrategy  # noqa: F401
from strategy.plugins.smart_money import SmartMoneyStrategy     # noqa: F401
from strategy.plugins.wyckoff import WyckoffStrategy           # noqa: F401
