"""Shared set-up for the suite."""
import socketserver

# A server looks every half second whether it was asked to stop, so each test that stops one waited up to
# that long. Look every 10 ms instead.
socketserver.BaseServer.serve_forever.__defaults__ = (0.01,)
