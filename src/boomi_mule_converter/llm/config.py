"""
LLM constants — fallback model is fixed here (not environment-driven).

Primary model and API key come from environment (see env_config.py).
"""

# Single fallback when primary Gemini model fails (all Generator + Fixer tasks)
GEMINI_FALLBACK_MODEL = "gemini-3-flash-preview"

# Default primary when BOOMI_MULE_GEMINI_MODEL is unset
DEFAULT_PRIMARY_MODEL = "gemini-3.5-flash"
