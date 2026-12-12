"""Validate an opt-in visual-only Android boot branding profile.

A profile is data, not an Android product identity or a licence to alter
upstream notices. Do not silently change package names or build properties.
"""
import json
from pathlib import Path
import re

DEFAULT = {
    'schema_version': 1,
    'brand': 'Nexus',
    'os_label': 'NEXUS',
    'boot': {'background': '#0b0d17', 'badge_fill': '#162844',
             'accent': '#63b7ff', 'foreground': '#e0efff', 'badge_letter': 'N'},
}
COLOR = re.compile(r'#[0-9a-fA-F]{6}\Z')
LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._-]{0,23}\Z')


def validate(profile):
    if not isinstance(profile, dict) or set(profile) != {'schema_version', 'brand', 'os_label', 'boot'}:
        raise ValueError('Invalid profile fields')
    if type(profile['schema_version']) is not int or profile['schema_version'] != 1:
        raise ValueError('Unsupported profile version')
    for key in ('brand', 'os_label'):
        if not isinstance(profile[key], str) or not LABEL.fullmatch(profile[key]):
            raise ValueError(f'Invalid {key}')
    boot = profile['boot']
    if not isinstance(boot, dict) or set(boot) != {'background','badge_fill','accent','foreground','badge_letter'}:
        raise ValueError('Invalid boot fields')
    for key in ('background', 'badge_fill', 'accent', 'foreground'):
        if not isinstance(boot[key], str) or not COLOR.fullmatch(boot[key]):
            raise ValueError(f'Invalid {key}')
    if not isinstance(boot['badge_letter'], str) or not re.fullmatch(r'[A-Z]', boot['badge_letter']):
        raise ValueError('badge_letter must be a single uppercase ASCII letter')
    return profile


def load(path):
    data = Path(path).read_bytes()
    if len(data) > 8192:
        raise ValueError('Profile too large')
    return validate(json.loads(data))
