"""Offline FIS-B weather server for Home Assistant.

Receives FIS-B ground uplinks (978 MHz UAT) through dump978-fa, decodes the weather
products and builds a local forecast. Not for flight use.
"""

__version__ = "0.1.0"
