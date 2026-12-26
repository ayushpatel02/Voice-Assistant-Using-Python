# Decisions

One entry per design choice, newest last. Each says what was decided, why, and
what it rules out — so the next stage, or the next person, starts from the same
footing instead of relitigating it.

## D1 — Gesture recognition runs locally; the LLM receives text events, never frames

Hand tracking and classification happen on this machine. What crosses into the
assistant is a short text event such as `[gesture: thumbs_down, 0.91]`.

*Why:* a 21-point skeleton is 63 numbers. Sending 30 frames a second to a
vision model would be slow, expensive, and worse at the job — the landmarks
already discard lighting, background and skin tone, which is exactly what makes
a small classifier trainable on a few hundred samples.

*Rules out:* streaming camera frames to the LLM; any cloud vision API in the
recognition path. Keeps the door open for a one-off frame to a multimodal model
for *"what am I holding?"*, which is a different question from gesture control.

*Follows from it:* the store keeps landmark numbers, not video, so the data is
small, private and quick to retrain on.

## D2 — The maths layer stays independent of mediapipe, so it can be tested anywhere

Normalisation, features, smoothing, thresholding and the classifier operate on
plain NumPy arrays and import nothing from mediapipe. Only the thin capture and
landmark adapters touch it, and they import it lazily.

*Why:* two reasons, one principled and one practical. Principled: it is the
same rule the rest of this repo already follows for sounddevice, websockets and
pywebview — heavy dependencies are imported inside the method that needs them,
so the package imports and the suite runs without them. Practical: there is no
mediapipe wheel for Linux on Python 3.13, which is the development container,
so anything that imports mediapipe cannot be executed here at all. mediapipe
1.5.0 does publish `py3-none-win_amd64` and macOS wheels, so the user's machine
is unaffected.

*Rules out:* calling mediapipe from inside the feature or model code, and
testing by mocking it.

*Consequence to accept honestly:* camera, landmark and live-loop code can be
written and reviewed in the container but only *run* on the user's machine.
Every acceptance check involving a webcam is the user's to perform.
