"""
Dell Boomi → Mule 4 — Template Renderer
Jinja2-based template engine. Resolves templates from pack hierarchy.
"""
from __future__ import annotations
from pathlib import Path
from typing import Any, Dict, List, Optional
try:
    from jinja2 import Environment, FileSystemLoader, BaseLoader, TemplateNotFound, StrictUndefined
    HAS_JINJA = True
except ImportError:
    HAS_JINJA = False
import logging
from boomi_mule_converter.branding import LOG_ROOT

logger = logging.getLogger(LOG_ROOT)


class TemplateRenderer:
    """
    Renders Jinja2 templates from the plugin template hierarchy.
    Resolution order: user override > target plugin pack > global defaults.
    """

    def __init__(self, template_dirs: List[Path] = None):
        self.template_dirs = template_dirs or []
        if HAS_JINJA and self.template_dirs:
            self._env = Environment(
                loader=FileSystemLoader([str(d) for d in self.template_dirs]),
                undefined=StrictUndefined,
                trim_blocks=True,
                lstrip_blocks=True,
            )
        else:
            self._env = None

    def render(self, template_name: str, context: Dict[str, Any]) -> str:
        """Render a named template from the template dirs."""
        if not HAS_JINJA:
            raise RuntimeError("jinja2 not installed. Run: pip install jinja2")
        if not self._env:
            raise RuntimeError("No template directories configured")
        tmpl = self._env.get_template(template_name)
        return tmpl.render(**context)

    def render_string(self, template_str: str, context: Dict[str, Any]) -> str:
        """Render a template string directly."""
        if not HAS_JINJA:
            # Simple variable substitution fallback
            result = template_str
            for k, v in context.items():
                result = result.replace(f"{{{{{k}}}}}", str(v))
            return result
        env = Environment(loader=BaseLoader(), undefined=StrictUndefined,
                          trim_blocks=True, lstrip_blocks=True)
        tmpl = env.from_string(template_str)
        return tmpl.render(**context)

    def add_template_dir(self, path: Path):
        self.template_dirs.append(path)
        if HAS_JINJA:
            self._env = Environment(
                loader=FileSystemLoader([str(d) for d in self.template_dirs]),
                undefined=StrictUndefined,
                trim_blocks=True,
                lstrip_blocks=True,
            )
