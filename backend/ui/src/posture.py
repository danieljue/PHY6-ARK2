"""What this container can prove about its own exposure, measured at request time.

Every row on `/v2/posture/` is a measurement taken when the page was asked for, not a
fact recited from a document. The module is pure: each probe takes the calls it needs as
injectable callables, classifies the answer into the four-word vocabulary, and formats
the sentence. The view supplies the real calls.

The vocabulary is `pass / fail / warn / unknown`. A probe that raises becomes `unknown`
with the exception type named -- never a 500, never a silent pass. An operator who reads
`unknown` knows a probe could not run; an operator who reads `fail` knows what the
measurement said.

Nothing here writes: no key is set in redis, no document is written to Elasticsearch,
and the only calls against the broker and the cluster are the two un-credentialled
probes themselves. The secret row shows presence and length only -- a value that never
leaves the process cannot be leaked by the page.
"""

from __future__ import annotations

PASS = "pass"
FAIL = "fail"
WARN = "warn"
UNKNOWN = "unknown"

#: The variable this page looks for, named so the probe's how-sentence can be exact.
SECRET_ENV_VAR = "TA_SECRET_KEY"

#: The uid whose presence is the fail case for the first row.
ROOT_UID = 0


def _row(
    fact: str,
    value: str,
    how: str,
    outcome: str,
    consequence: str,
    error: str = "",
) -> dict:
    """One table row. `error` is the exception type named when the outcome is unknown."""
    return {
        "fact": fact,
        "value": value,
        "how": how,
        "outcome": outcome,
        "consequence": consequence,
        "error": error,
    }


def _unknown(fact, how, consequence, error) -> dict:
    """The one shape a raising probe may take: named, and never a silent pass."""
    return _row(
        fact=fact,
        value=UNKNOWN,
        how=how,
        outcome=UNKNOWN,
        consequence=consequence,
        error=type(error).__name__,
    )


def probe_uid(geteuid) -> dict:
    """The uid this process runs as. `geteuid` is `os.geteuid`."""
    how = "os.geteuid() was called on this process"
    consequence_if_root = (
        "this process is a root shell on the 47 TB media mount: any code path that "
        "escapes the app runs as root over every media file"
    )
    try:
        uid = geteuid()
    except Exception as error:
        return _unknown(
            "Process uid",
            how,
            "the uid cannot be read here, so the run-as claim is unproven",
            error,
        )
    if uid == ROOT_UID:
        return _row("Process uid", f"{uid} (root)", how, FAIL, consequence_if_root)
    return _row(
        "Process uid",
        str(uid),
        how,
        PASS,
        "this process does not hold uid 0, so an escape is not automatically a root "
        "shell",
    )


def probe_secret_key(getenv) -> dict:
    """Whether the session key came from the environment -- presence and length only.

    `getenv` is `os.environ.get`. The value is never returned, never stored, never
    rendered; the length is the only quantity about it that leaves this function.
    """
    how = (
        f"os.environ.get({SECRET_ENV_VAR}) was checked for presence, and only its "
        "length was measured; the value is never shown"
    )
    try:
        value = getenv(SECRET_ENV_VAR)
    except Exception as error:
        return _unknown(
            "Session signing key source",
            how,
            "the environment cannot be read here, so the key's origin is unproven",
            error,
        )
    if value is None:
        return _row(
            "Session signing key source",
            "absent from the environment",
            how,
            FAIL,
            "sessions are signed with a key derived from the admin password",
        )
    return _row(
        "Session signing key source",
        f"present, {len(str(value))} characters",
        how,
        PASS,
        "session signing does not depend on the admin password",
    )


def probe_redis(ping) -> dict:
    """Whether the broker answers PING without credentials. `ping` sends the probe.

    `ping` builds its connection from the configured broker URL with the credentials
    stripped out, and answers True when PING is answered. This page measures it -- it
    does not read a setting that claims to describe it.
    """
    how = (
        "a PING was sent over a connection built from the configured broker URL with "
        "the credentials removed, and the answer was read"
    )
    try:
        answered = ping()
    except Exception as error:
        # A refusal IS the measurement. An unauthenticated PING against a protected redis
        # raises AuthenticationError (NOAUTH), and reporting that as "unknown" would make
        # the one row this screen exists for go blank exactly when the broker is locked --
        # the same mistake as reading a failed login as "no data".
        if "auth" in type(error).__name__.lower() or "NOAUTH" in str(error):
            return _row(
                "Broker authentication",
                "PING refused with no credentials (the broker demanded authentication)",
                how,
                PASS,
                "the broker does not answer until it is given credentials",
            )
        return _unknown(
            "Broker authentication",
            how,
            "the broker could not be probed here, so its posture is unproven",
            error,
        )
    if answered:
        return _row(
            "Broker authentication",
            "PING answered with no credentials",
            how,
            FAIL,
            "anything that can reach the broker port can read and write the queue and "
            "the task results",
        )
    return _row(
        "Broker authentication",
        "PING refused with no credentials",
        how,
        PASS,
        "the broker does not answer until it is given credentials",
    )


def probe_elasticsearch(status_code) -> dict:
    """Whether Elasticsearch rejects an unauthenticated request.

    `status_code` is one GET with no credentials, returning the HTTP status it got:
    401 means secured, 200 means open. Anything else is a warning this probe does not
    claim to explain.
    """
    how = (
        "one GET to the configured Elasticsearch URL with no credentials was sent, "
        "and the HTTP status of the answer is the measurement"
    )
    try:
        code = status_code()
    except Exception as error:
        return _unknown(
            "Elasticsearch authentication",
            how,
            "the cluster could not be probed here, so its posture is unproven",
            error,
        )
    if code == 401:
        return _row(
            "Elasticsearch authentication",
            "HTTP 401 without credentials",
            how,
            PASS,
            "the archive refuses unauthenticated reads",
        )
    if code == 200:
        return _row(
            "Elasticsearch authentication",
            "HTTP 200 without credentials",
            how,
            FAIL,
            "the whole archive is readable and writable by anyone who can reach this "
            "port",
        )
    return _row(
        "Elasticsearch authentication",
        f"HTTP {code} without credentials",
        how,
        WARN,
        "the cluster answered with an unexpected status, so this probe does not know "
        "what to conclude",
    )


def probe_media(stat, writable, path: str) -> dict:
    """Media-directory ownership and writability, as this process sees them.

    `stat` is `os.stat`, `writable` is `path, os.W_OK -> bool`, and `path` is the
    configured media directory. The owner uid comes from the inode, not from a claim.
    """
    how = (
        f"os.stat({path}) and os.access(path, os.W_OK) were called on this process; "
        "the owner uid comes from the inode"
    )
    try:
        info = stat(path)
        can_write = writable(path)
    except Exception as error:
        return _unknown(
            "Media directory",
            how,
            "the media directory could not be inspected here, so its posture is "
            "unproven",
            error,
        )
    uid = getattr(info, "st_uid", None)
    value = (
        f"owned by uid {uid}, writable by this process: {'yes' if can_write else 'no'}"
    )
    if can_write:
        return _row(
            "Media directory",
            value,
            how,
            WARN,
            "this process can create, replace or delete files on the media mount",
        )
    return _row(
        "Media directory",
        value,
        how,
        PASS,
        "media files are not writable by this process",
    )


def probe_ytdlp(import_version) -> dict:
    """The yt-dlp version the download path would use, if it can be read cheaply.

    `import_version` imports yt_dlp and returns `__version__`. An ImportError is the
    expected unknown: the package is not importable in this process, and the row says
    so rather than omitting the fact.
    """
    how = (
        "yt_dlp was imported and its __version__ was read -- the same import the "
        "download path makes"
    )
    try:
        version = import_version()
    except Exception as error:
        return _unknown(
            "yt-dlp version",
            how,
            "the download tool's version cannot be read here, so it is unproven",
            error,
        )
    return _row(
        "yt-dlp version",
        str(version),
        how,
        PASS,
        "this is the version the download path would call; compare it against the "
        "yt-dlp advisories",
    )


def _path_or_empty(media_path) -> str:
    """The configured media path, or an empty string when asking for it raised.

    Accepts either a path or a zero-argument function that returns one: the view resolves
    it before calling `rows`, and a caller (or a test) may hand over the function itself.
    Both shapes arrived here during this package's short life, and a mismatch cost the row
    its measurement rather than the page.
    """
    if isinstance(media_path, str):
        return media_path
    try:
        return str(media_path())
    except Exception:
        return ""


def rows(
    *,
    geteuid,
    getenv,
    redis_ping,
    es_status,
    media_stat,
    media_writable,
    media_path,
    ytdlp_version,
) -> list[dict]:
    """Every row, in the order the page shows them. Each probe is independent.

    One probe raising cannot take another down: each is classified on its own, and an
    `unknown` row names its exception while the rest still carry measurements.
    """
    return [
        probe_uid(geteuid),
        probe_secret_key(getenv),
        probe_redis(redis_ping),
        probe_elasticsearch(es_status),
        probe_media(media_stat, media_writable, _path_or_empty(media_path)),
        probe_ytdlp(ytdlp_version),
    ]
