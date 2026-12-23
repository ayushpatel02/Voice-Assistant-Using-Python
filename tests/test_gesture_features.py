"""The canonical hand frame, and the features built on it.

These are the properties the whole classifier rests on: the same hand shape
must produce the same numbers wherever it is in the frame, however far from
the camera, and whichever hand it is. No camera and no model file involved.
"""

from __future__ import annotations

import numpy as np
import pytest

from jarvis.gesture.features import (
    EXTRA_SIZE,
    FEATURE_SIZE,
    FEATURE_VERSION,
    MIDDLE_MCP,
    POSE_SIZE,
    WRIST,
    canonical,
    extra_features,
    feature_vector,
    normalise,
)


def a_hand(seed: int = 7) -> np.ndarray:
    """A plausible hand: 21 points scattered in front of the camera."""
    rng = np.random.default_rng(seed)
    return rng.normal(loc=(0.5, 0.5, 0.0), scale=0.08, size=(21, 3))


# --------------------------------------------------------------------------
# The three invariants
# --------------------------------------------------------------------------


def test_moving_the_hand_across_the_frame_changes_nothing():
    hand = a_hand()
    moved = hand + np.array([0.3, -0.2, 0.05])
    np.testing.assert_allclose(normalise(hand), normalise(moved), atol=1e-9)


@pytest.mark.parametrize("factor", [0.25, 2.0, 11.0])
def test_moving_closer_to_the_camera_changes_nothing(factor):
    """Scaling every point is what stepping towards the camera looks like."""
    hand = a_hand()
    np.testing.assert_allclose(normalise(hand), normalise(hand * factor), atol=1e-9)


def test_a_left_hand_is_mirrored_onto_the_right():
    """One model serves both hands, so a left thumbs-up must land where a
    right thumbs-up does."""
    right = a_hand()
    left = right.copy()
    left[:, 0] *= -1  # the same pose, seen as the other hand

    np.testing.assert_allclose(
        normalise(right, "Right"), normalise(left, "Left"), atol=1e-9
    )
    # And without the handedness it would *not* match — which is why the
    # tracker's handedness has to be carried through.
    assert not np.allclose(normalise(right, "Right"), normalise(left, "Right"))


@pytest.mark.parametrize("hand_label", ["Left", "left", "LEFT"])
def test_handedness_is_read_loosely(hand_label):
    right = a_hand()
    left = right.copy()
    left[:, 0] *= -1
    np.testing.assert_allclose(
        normalise(right, "Right"), normalise(left, hand_label), atol=1e-9
    )


# --------------------------------------------------------------------------
# What the canonical frame guarantees
# --------------------------------------------------------------------------


def test_the_wrist_sits_at_the_origin_and_the_palm_measures_one():
    points = canonical(a_hand(), "Right")
    np.testing.assert_allclose(points[WRIST], [0, 0, 0], atol=1e-12)
    assert np.isclose(np.linalg.norm(points[MIDDLE_MCP]), 1.0)


def test_a_collapsed_hand_does_not_divide_by_zero():
    """A tracker can emit identical points on a bad frame; that must not
    poison the dataset with NaN."""
    flat = np.zeros((21, 3))
    assert np.isfinite(normalise(flat)).all()


@pytest.mark.parametrize("bad", [np.zeros((21, 2)), np.zeros((20, 3)), np.zeros(63)])
def test_a_wrongly_shaped_hand_is_rejected_loudly(bad):
    with pytest.raises(ValueError, match="21 landmarks"):
        normalise(bad)


# --------------------------------------------------------------------------
# Sizes and the hand-made features
# --------------------------------------------------------------------------


def test_the_vector_is_the_size_everything_downstream_expects():
    assert normalise(a_hand()).shape == (POSE_SIZE,)
    assert extra_features(a_hand()).shape == (EXTRA_SIZE,)
    assert feature_vector(a_hand()).shape == (FEATURE_SIZE,)
    assert FEATURE_SIZE == POSE_SIZE + EXTRA_SIZE == 72
    assert FEATURE_VERSION == 1


def test_a_straight_finger_and_a_folded_one_are_told_apart():
    """The curl cosine is the feature that separates a fist from a palm."""
    straight = a_hand()
    straight[5], straight[6], straight[8] = (
        np.array([0.0, 0.0, 0.0]),
        np.array([0.0, 1.0, 0.0]),
        np.array([0.0, 2.0, 0.0]),
    )
    folded = straight.copy()
    folded[8] = np.array([0.0, 0.0, 0.0])  # tip back at the knuckle

    index_curl = 1  # thumb, index, middle, ring, pinky
    assert extra_features(straight)[index_curl] < -0.9  # extended
    assert extra_features(folded)[index_curl] > 0.9     # folded back


def test_a_pinch_shows_up_as_a_short_thumb_to_index_distance():
    open_hand = a_hand()
    open_hand[4] = np.array([0.9, 0.5, 0.0])   # thumb tip far from
    open_hand[8] = np.array([0.1, 0.5, 0.0])   # index tip

    pinched = open_hand.copy()
    pinched[4] = pinched[8] + 1e-3

    thumb_to_index = EXTRA_SIZE - 4
    assert extra_features(pinched)[thumb_to_index] < extra_features(open_hand)[thumb_to_index]


def test_features_survive_a_move_and_a_resize_together():
    """The property that actually matters live: same pose, different place
    and distance, same numbers."""
    hand = a_hand()
    elsewhere = hand * 3.0 + np.array([-1.0, 2.0, 0.4])
    np.testing.assert_allclose(
        feature_vector(hand, "Right"), feature_vector(elsewhere, "Right"), atol=1e-9
    )
