"""
Minimal Pydantic-compatible base for environments where pydantic is not installed.
In production, install pydantic>=2.0 and real pydantic will be used automatically.

KEY FIX: Field(default_factory=...) must NOT evaluate the factory at class definition time.
It must return a sentinel and evaluate the factory at instance creation time.
"""
import uuid
from typing import Any, Dict, List, Optional, get_type_hints
from enum import Enum


class _FieldDescriptor:
    """Sentinel that carries the factory/default without evaluating it."""
    def __init__(self, default=None, default_factory=None, **kwargs):
        self.default         = default
        self.default_factory = default_factory

    def make_value(self):
        if self.default_factory is not None:
            return self.default_factory()
        return self.default


class Field:
    """Return a _FieldDescriptor sentinel — evaluated per instance, not at class time."""
    def __new__(cls, default=None, default_factory=None, **kwargs):
        return _FieldDescriptor(default=default, default_factory=default_factory)


class BaseModel:
    """
    Minimal pydantic-like BaseModel.
    Field(default_factory=...) is evaluated fresh for every instance.
    """

    def __init__(self, **kwargs):
        # Collect all _FieldDescriptor class-level defaults
        class_defaults = {}
        for klass in reversed(type(self).__mro__):
            for attr, val in vars(klass).items():
                if isinstance(val, _FieldDescriptor):
                    class_defaults[attr] = val

        # Apply kwargs first
        for k, v in kwargs.items():
            setattr(self, k, v)

        # Apply defaults for any field not provided in kwargs
        for attr, descriptor in class_defaults.items():
            if not hasattr(self, attr) or isinstance(getattr(self, attr), _FieldDescriptor):
                setattr(self, attr, descriptor.make_value())

    def model_dump(self) -> Dict[str, Any]:
        result = {}
        for k, v in vars(self).items():
            if k.startswith('_'):
                continue
            if isinstance(v, _FieldDescriptor):
                continue  # skip un-initialised descriptors
            result[k] = self._serialise(v)
        return result

    @staticmethod
    def _serialise(v):
        if isinstance(v, BaseModel):
            return v.model_dump()
        if isinstance(v, list):
            return [BaseModel._serialise(i) for i in v]
        if isinstance(v, dict):
            return {kk: BaseModel._serialise(vv) for kk, vv in v.items()}
        if isinstance(v, Enum):
            return v.value
        return v
