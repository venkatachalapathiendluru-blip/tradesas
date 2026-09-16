from django.apps import AppConfig


class MbieConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'mbie'
    verbose_name = 'MBIE — Market Behavior & Intelligence Engine'

    def ready(self):
        # Ensure the TradeMemory submodule model registers with Django's app
        # registry so makemigrations/migrate see it (the model lives in
        # mbie/trade_memory/models.py, which nothing imported at startup).
        import mbie.trade_memory.models  # noqa: F401
