"""Hand-gesture recognition, running entirely on this machine.

The assistant receives a short text event such as ``[gesture: thumbs_up, 0.94]``
and never a camera frame — see D1 in DECISIONS.md.

Only :mod:`jarvis.gesture.capture` and :mod:`jarvis.gesture.landmarks` touch
OpenCV and mediapipe, and both import them lazily. Everything else —
:mod:`jarvis.gesture.features`, :mod:`jarvis.gesture.store` — is plain NumPy and
SQLite, so it can be tested anywhere (D2).
"""
