import os


class Settings:
    MAPS_KEY = os.getenv("SOURCE_KEY")


settings = Settings()
