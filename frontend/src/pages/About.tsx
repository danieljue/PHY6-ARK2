/**
 * What this build is, said plainly.
 *
 * The claim that matters is not "another TubeArchivist" -- it is that this archive can
 * answer a question about what was SAID, cite the second, and be driven by an agent. Every
 * line below is a thing the code does; nothing here is a promise.
 */
const About = () => {
  return (
    <>
      <title>PHY6 ARK2 | About</title>

      <div className="boxed-content">
        <div className="title-bar">
          <h1>PHY6 ARK2</h1>
        </div>

        <div className="about-section">
          <h2>A private archive that answers questions</h2>
          <p>
            ARK2 keeps a copy of the videos you care about and makes them searchable by what was{' '}
            <em>said</em> in them: every hit carries the second it was spoken and a link that starts
            playback there. It is built on TubeArchivist v0.6.0 and keeps everything that project
            does -- subscriptions, downloads, playback, playlists -- and adds the parts an archive
            needs once it is big enough to answer questions rather than just hold files.
          </p>
        </div>

        <div className="about-section">
          <h2>What it does that a plain downloader does not</h2>
          <p>
            <strong>Search the speech.</strong> Captions and comments, with cue-level precision
            where the transcript allows it and an honest ~ where it cannot.
          </p>
          <p>
            <strong>Caption the streams.</strong> A video YouTube never captioned can be transcribed
            locally, on your own GPU; the result is added as a new track and an existing caption is
            never touched.
          </p>
          <p>
            <strong>Pace the acquisition.</strong> A per-hour ceiling, one voice towards YouTube at
            a time, jitter that backs off when it is pushed, and a disk floor that refuses to start
            rather than fill the pool.
          </p>
          <p>
            <strong>Say what it did.</strong> Every run records why it stopped -- allowance spent,
            disk floor, stop pressed, YouTube pushing back -- and a refused write is never reported
            as a success.
          </p>
          <p>
            <strong>Be readable by an agent.</strong> The API is what a research agent needs: ask
            what was said, get timestamps and links back, and cite them. A small MCP server ships
            alongside it.
          </p>
        </div>

        <div className="about-section">
          <h2>What it is not</h2>
          <p>
            It is not a YouTube mirror and it is not trying to be one: it holds what you chose to
            keep, and the coverage panel tells you honestly how much of that is searchable. It is
            also not the upstream project -- bugs belong here, and upstream release notes describe a
            different tree.
          </p>
        </div>

        <div className="about-section">
          <h2>Licence</h2>
          <p>
            GPL-3.0, the same licence as the project it is built on. TubeArchivist is the work of
            its authors; this fork adds the transcript, pacing, backup-integrity and agent-facing
            layers.
          </p>
        </div>
      </div>
    </>
  );
};

export default About;
