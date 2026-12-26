"""Turning 21 hand landmarks into something a classifier can learn from.

Raw landmark coordinates move when you move: closer to the camera, or to the
left of the frame, and every number changes while the hand shape does not. A
classifier trained on them learns the position as much as the pose. So each
hand is put into a canonical frame first — anchored at the wrist, scaled by
the palm, and mirrored so one model serves both hands.

Nothing here imports mediapipe or OpenCV. It takes an array of shape (21, 3)
from whatever produced it, which is what makes the whole layer testable with
no camera and no model file (D2).

Landmark numbering is mediapipe's: 0 is the wrist, 4/8/12/16/20 are the
fingertips, and 9 is the base of the middle finger.
"""

from __future__ import annotations

import numpy as np

#: Bump when the meaning of a feature vector changes, so that stored samples
#: are never silently mixed with ones computed a different way.
FEATURE_VERSION = 1

WRIST = 0
MIDDLE_MCP = 9
THUMB_TIP = 4
FINGER_TIPS = (8, 12, 16, 20)

#: (base, joint, tip) per finger. The angle is measured *at the joint*.
_FINGER_JOINTS = (
    (2, 3, 4),     # thumb:  MCP, IP,  TIP
    (5, 6, 8),     # index:  MCP, PIP, TIP
    (9, 10, 12),   # middle
    (13, 14, 16),  # ring
    (17, 18, 20),  # pinky
)

#: 21 points * 3 coordinates.
POSE_SIZE = 63
#: 5 curl cosines + 4 thumb-to-fingertip distances.
EXTRA_SIZE = 9
FEATURE_SIZE = POSE_SIZE + EXTRA_SIZE

_EPS = 1e-8


def _as_points(landmarks) -> np.ndarray:
    points = np.asarray(landmarks, dtype=np.float64)
    if points.shape != (21, 3):
        raise ValueError(f"expected 21 landmarks of (x, y, z), got {points.shape}")
    return points


def _is_left(handedness: str | None) -> bool:
    return bool(handedness) and str(handedness).strip().lower().startswith("l")


def canonical(landmarks, handedness: str | None = None) -> np.ndarray:
    """Put one hand into a canonical frame: (21, 3), wrist at the origin.

    Three things are removed, in this order:

    * **where the hand is** — every point is measured from the wrist;
    * **how big it looks** — divided by the wrist-to-middle-knuckle distance,
      which stands in for palm size and so cancels distance from the camera;
    * **which hand it is** — a left hand is mirrored in x, so a left thumbs-up
      and a right thumbs-up land in the same place and one model serves both.

    A degenerate hand (every point identical, which a tracker can emit on a
    bad frame) would divide by zero, so the scale is floored instead.
    """
    points = _as_points(landmarks)
    centred = points - points[WRIST]

    palm = float(np.linalg.norm(centred[MIDDLE_MCP]))
    centred /= max(palm, _EPS)

    if _is_left(handedness):
        centred[:, 0] *= -1.0
    return centred


def normalise(landmarks, handedness: str | None = None) -> np.ndarray:
    """:func:`canonical`, flattened to the 63-value pose vector."""
    return canonical(landmarks, handedness).reshape(-1)


def extra_features(landmarks, handedness: str | None = None) -> np.ndarray:
    """Nine hand-made features that the raw coordinates express only implicitly.

    Five **curl cosines**, one per finger, measured at the middle joint: +1 is
    a finger folded back on itself, -1 is straight. The cosine is returned
    rather than the angle because it needs no ``arccos``, cannot produce NaN
    at the boundaries, and is monotone in the angle anyway.

    Four **pinch distances**, thumb tip to each fingertip, in palm units. A
    pinch is obvious in these and subtle in the coordinates.
    """
    points = canonical(landmarks, handedness)

    curls = np.empty(len(_FINGER_JOINTS))
    for i, (base, joint, tip) in enumerate(_FINGER_JOINTS):
        a = points[base] - points[joint]
        b = points[tip] - points[joint]
        denominator = np.linalg.norm(a) * np.linalg.norm(b)
        curls[i] = float(a @ b / denominator) if denominator > _EPS else 0.0

    thumb = points[THUMB_TIP]
    pinches = np.array(
        [float(np.linalg.norm(thumb - points[t])) for t in FINGER_TIPS]
    )
    return np.concatenate([curls, pinches])


def feature_vector(landmarks, handedness: str | None = None) -> np.ndarray:
    """The full 72-value vector a model is trained on."""
    return np.concatenate(
        [normalise(landmarks, handedness), extra_features(landmarks, handedness)]
    )
