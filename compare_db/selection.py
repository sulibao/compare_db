"""Table selection rules shared by collection and comparison."""

from fnmatch import fnmatchcase

BASE_OBJECT_TYPES = ("table",)
VIEW_OBJECT_TYPES = ("view", "materialized_view")


def is_supported_object_type(object_type, include_views):
    if object_type in BASE_OBJECT_TYPES:
        return True
    return include_views and object_type in VIEW_OBJECT_TYPES


def matches_filters(name, include, exclude, case_insensitive=False):
    """Return True when name matches an include pattern and no exclude pattern."""
    candidate = name.casefold() if case_insensitive else name
    patterns = (
        [pattern.casefold() for pattern in include]
        if case_insensitive
        else include
    )
    excluded = (
        [pattern.casefold() for pattern in exclude]
        if case_insensitive
        else exclude
    )
    included = any(fnmatchcase(candidate, pattern) for pattern in patterns)
    if not included:
        return False
    return not any(fnmatchcase(candidate, pattern) for pattern in excluded)
