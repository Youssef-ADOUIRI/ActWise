import pytest

from actwise.retrieval.systems import PROFILES, SYSTEMS, served_system


def test_each_profile_serves_a_known_system():
    """Every PROFILE names a system the registry can build."""
    assert all(served_system(profile) in SYSTEMS for profile in PROFILES)


def test_an_unknown_profile_is_refused_with_the_valid_ones():
    """A typo in PROFILE stops the API at start-up, naming the profiles that exist."""
    with pytest.raises(ValueError, match="local, cloud"):
        served_system("prod")
