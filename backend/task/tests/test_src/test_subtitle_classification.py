"""A throttled fetch is not a video without captions.

YouTube answers the timedtext endpoint with 429 under load. The subtitle fetch retries and
gives up, no track is indexed, and the sweep used to call that "no-captions-available" --
a DEAD result, so the video was written off for thirty days. The sweep's own cooldown
comment said "a gap may just be a transient 429"; the classification defeated it.

What separates the two cases is knowable before any fetch: the metadata says which tracks
exist. These tests pin that the verdict comes from the listing, not from the fetch result.
"""

from task.src import supplement


class _Video:
    """stand-in for YoutubeVideo covering the four states fix_subtitles distinguishes"""

    def __init__(self, es_doc=True, has_subs=False, meta=True, fetched=0):
        # a real ES document is never an empty dict -- the sweep's first question is
        # whether one exists at all
        self.json_data = {"_id": "x"} if es_doc else {}
        if has_subs:
            self.json_data["subtitles"] = [{"lang": "en"}]
        self.youtube_meta = {"id": "x"} if meta else {}
        self.error = "ERROR: [youtube] x: This video is unavailable"
        self._fetched = fetched

    def get_from_es(self):
        return self.json_data

    def get_from_youtube(self):
        return self.youtube_meta

    def check_subtitles(self):
        if self._fetched:
            self.json_data["subtitles"] = [{"lang": "en"} for _ in range(self._fetched)]

    def upload_to_es(self):
        self.uploaded = True
        return 200


class _SubtitleHandler:
    """what the metadata says is on offer, with no network involved"""

    listed = [{"lang": "en"}]

    def __init__(self, video):
        self.video = video

    def get_subtitles(self):
        return list(self.listed)


def _install(monkeypatch, video, listed):
    monkeypatch.setattr(supplement, "YoutubeVideo", lambda yt_id: video)
    handler = type("Handler", (_SubtitleHandler,), {"listed": listed})
    monkeypatch.setattr(supplement, "YoutubeSubtitle", handler)


def test_a_listed_track_that_never_arrives_is_transient(monkeypatch):
    """429 with tracks on offer: retry later, do not call the video captionless."""
    video = _Video(fetched=0)
    _install(monkeypatch, video, listed=[{"lang": "en"}])

    result = supplement.fix_subtitles("abc12345678")

    assert result.startswith("captions-listed-but-fetch-failed")
    assert result not in supplement.DEAD_RESULTS


def test_a_video_with_nothing_on_offer_is_dead(monkeypatch):
    """No tracks in the metadata at all is a real verdict, and stays one."""
    video = _Video(fetched=0)
    _install(monkeypatch, video, listed=[])

    result = supplement.fix_subtitles("abc12345678")

    assert result == "no-captions-available"
    assert result in supplement.DEAD_RESULTS


def test_a_track_that_arrives_is_indexed(monkeypatch):
    video = _Video(fetched=1)
    _install(monkeypatch, video, listed=[{"lang": "en"}])

    assert supplement.fix_subtitles("abc12345678") == "ok (1 tracks)"
    assert getattr(video, "uploaded", False) is True


def test_an_already_captioned_video_is_left_alone(monkeypatch):
    """Existing captions are never touched -- not even looked at."""
    video = _Video(has_subs=True)
    _install(monkeypatch, video, listed=[{"lang": "en"}])

    assert supplement.fix_subtitles("abc12345678") == "already-has-subs"
    assert not getattr(video, "uploaded", False)


def test_a_video_without_metadata_is_not_a_captions_verdict(monkeypatch):
    """No metadata means the question was never asked."""
    video = _Video(meta=False)
    _install(monkeypatch, video, listed=[{"lang": "en"}])

    result = supplement.fix_subtitles("abc12345678")

    assert result.startswith("no-yt-meta")
    assert result not in supplement.DEAD_RESULTS


def test_the_sweep_rests_between_videos_without_a_fixed_beat(monkeypatch):
    """Five seconds apart for an hour is a crawler; the interval has to vary."""
    slept = []
    monkeypatch.setattr(supplement.time, "sleep", lambda seconds: slept.append(seconds))

    for _ in range(40):
        supplement._rest(8)

    assert len(slept) == 40
    assert all(8 <= value <= 24 for value in slept), slept
    # a metronome is the thing being avoided
    assert len(set(slept)) > 30
