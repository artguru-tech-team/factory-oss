#!/usr/bin/env python3
"""Setup for the navigation browser test: same seeded factory as the PM browser test
(projects across sweep groups, a Now lane, release products, comms, autopilot, an
inbox item, a prototype), because the nav must open every screen without an error.
Prints one JSON line with the URL; serves until killed.
"""
import setup_pm_browser

if __name__ == "__main__":
    setup_pm_browser.main()
