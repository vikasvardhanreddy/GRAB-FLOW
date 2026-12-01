import { useRef, useState } from 'react';
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion';
import {
  ArrowDown,
  ArrowRight,
  AudioLines,
  Check,
  ChevronDown,
  Download,
  FileVideo2,
  Film,
  Github,
  LoaderCircle,
  Music2,
  Play,
  ShieldCheck,
  Sparkles,
  X,
} from 'lucide-react';

type Quality = {
  height: number;
  label: string;
  formatId?: string;
  fps: number;
  codec: string;
  container: string;
  size: number | null;
  sizeLabel: string | null;
  hdr: boolean;
};
type Audio = {
  id: string | null;
  label: string;
  format: string;
  codec: string;
  bitrate: number | null;
  size: number | null;
  sizeLabel: string | null;
};
type Analysis = {
  title: string;
  thumbnail: string | null;
  duration: number | null;
  uploader: string;
  qualities: Quality[];
  audioOptions: Audio[];
  isPlaylist: boolean;
  playlistCount: number | null;
  playlistItems?: { title: string; thumbnail: string | null; duration: number | null }[];
};
type Progress = {
  status: string;
  stage: string;
  percent: number | null;
  speed: string;
  eta: string;
  error?: string;
  jobId?: string;
};
type CookiePreferences = { preferences: boolean; analytics: boolean };
type DownloadChoice = {
  mode: 'video' | 'audio';
  height?: number;
  audioFormat: string;
  formatId?: string;
};

const storageGet = (key: string) => {
  try {
    return window.localStorage?.getItem(key) ?? null;
  } catch {
    return null;
  }
};
const storageSet = (key: string, value: string) => {
  try {
    window.localStorage?.setItem(key, value);
  } catch {
    // Storage can be unavailable in private browsing contexts.
  }
};
const storedCookiePreferences = (): CookiePreferences => {
  try {
    return JSON.parse(
      storageGet('grabflow-cookie-preferences') || '{"preferences":false,"analytics":false}',
    ) as CookiePreferences;
  } catch {
    return { preferences: false, analytics: false };
  }
};

function BrandMark() {
  return (
    <span className="brand-mark" aria-hidden="true">
      <svg viewBox="0 0 32 32" fill="none">
        <path d="M8 10h7a4 4 0 0 1 4 4v3" />
        <path d="M19 17v7m-4-4 4 4 4-4" />
        <path d="M8 21h4" />
        <circle cx="8" cy="10" r="1" />
      </svg>
    </span>
  );
}

function Brand({ footer = false }: { footer?: boolean }) {
  return (
    <a className={`brand ${footer ? 'brand-footer' : ''}`} href="#top" aria-label="GrabFlow home">
      <BrandMark />
      <span className="brand-word"><span>grab</span><span>flow</span><i /></span>
    </a>
  );
}

function App() {
  const [url, setUrl] = useState('');
  const [data, setData] = useState<Analysis | null>(null);
  const [tab, setTab] = useState<'video' | 'audio'>('video');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [progress, setProgress] = useState<Progress | null>(null);
  const [lastDownload, setLastDownload] = useState<DownloadChoice>({
    mode: 'video',
    height: 1080,
    audioFormat: 'original',
  });
  const [cookie, setCookie] = useState(storageGet('grabflow-consent') || '');
  const [cookiePrefs, setCookiePrefs] = useState(false);
  const [preferences, setPreferences] = useState<CookiePreferences>(storedCookiePreferences);
  const [showPlaylist, setShowPlaylist] = useState(false);
  const field = useRef<HTMLInputElement>(null);
  const reduce = useReducedMotion();
  const audioFormat = 'original';

  const analyze = async () => {
    setError('');
    setData(null);
    setProgress(null);
    const clean = url.trim();
    if (!clean) {
      setError('Add a video link to get started.');
      field.current?.focus();
      return;
    }
    setLoading(true);
    try {
      const res = await fetch('/api/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: clean, wholePlaylist: showPlaylist }),
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body.detail || 'We couldn’t read this video link.');
      setData(body);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'A network issue interrupted the request. Please try again.');
    } finally {
      setLoading(false);
    }
  };

  const startDownload = async (
    mode: 'video' | 'audio',
    height?: number,
    format = audioFormat,
    formatId?: string,
  ) => {
    if (!data) return;
    setError('');
    setLastDownload({ mode, height, audioFormat: format, formatId });
    setProgress({ status: 'queued', stage: 'Fetching', percent: 0, speed: '', eta: '' });
    try {
      const res = await fetch('/api/download', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: url.trim(), mode, height, formatId, audioFormat: format }),
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body.detail || 'Could not start the download.');
      const id = body.jobId as string;
      const stream = new EventSource(`/api/progress/${id}`);
      setProgress((p) => (p ? { ...p, jobId: id } : null));
      stream.onmessage = (event) => {
        const next = JSON.parse(event.data) as Progress;
        setProgress({ ...next, jobId: id });
        if (next.status === 'ready') {
          stream.close();
          const anchor = document.createElement('a');
          anchor.href = `/api/file/${id}`;
          anchor.download = '';
          document.body.appendChild(anchor);
          anchor.click();
          anchor.remove();
        }
        if (next.status === 'error' || next.status === 'cancelled') stream.close();
      };
      stream.onerror = () => {
        stream.close();
        setProgress((p) =>
          p?.status === 'ready'
            ? p
            : {
                status: 'error',
                stage: 'Error',
                percent: null,
                speed: '',
                eta: '',
                error: 'The progress connection was interrupted. Try again.',
              },
        );
      };
    } catch (e) {
      setProgress(null);
      setError(e instanceof Error ? e.message : 'Download could not start. Please try again.');
    }
  };

  const cancel = async () => {
    const id = progress?.jobId;
    if (id) await fetch(`/api/download/${id}`, { method: 'DELETE' });
    setProgress((p) => (p ? { ...p, status: 'cancelled', stage: 'Cancelled' } : null));
  };

  const formatDuration = (n: number | null) => {
    if (!n) return '—';
    const s = Math.floor(n);
    return `${Math.floor(s / 3600) ? `${Math.floor(s / 3600)}:` : ''}${String(
      Math.floor((s % 3600) / 60),
    ).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
  };

  const consent = (value: string) => {
    storageSet('grabflow-consent', value);
    if (value === 'necessary') setPreferences({ preferences: false, analytics: false });
    const nextPreferences =
      value === 'all'
        ? { preferences: true, analytics: true }
        : value === 'necessary'
          ? { preferences: false, analytics: false }
          : preferences;
    storageSet('grabflow-cookie-preferences', JSON.stringify(nextPreferences));
    setCookie(value);
    setCookiePrefs(false);
  };

  const running = progress && ['queued', 'downloading'].includes(progress.status);
  const animation = reduce ? { duration: 0.18 } : { duration: 0.45, ease: [0.22, 1, 0.36, 1] as const };

  return (
    <div className="app-shell">
      <header className="topbar">
        <Brand />
        <nav aria-label="Main navigation" className="nav-pill">
          <a href="#how">How it works</a>
          <a href="#faq">FAQ</a>
        </nav>
        <a className="header-cta" href="#grab">Paste a link <ArrowDown size={14} /></a>
      </header>

      <main id="top">
        <section className="hero-frame">
          <div className="hero-frame-top">
            <span>GRABFLOW <i>/</i> YOUR VIDEO TOOL</span>
            <span className="availability"><b /> READY WHEN YOU ARE</span>
          </div>
          <div className="hero-body">
            <motion.div
              className="hero-art"
              aria-hidden="true"
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              transition={animation}
            >
              <div className="art-label art-label-top">SOURCE <strong>01</strong></div>
              <div className="art-window">
                <div className="art-window-head"><span /><span /><span /><b>GRAB / FLOW</b></div>
                <div className="art-screen">
                  <div className="art-grid" />
                  <div className="art-play"><Play size={23} fill="currentColor" /></div>
                  <span className="art-scan" />
                  <div className="art-screen-meta"><span>VIDEO</span><span>READY TO KEEP</span></div>
                </div>
                <div className="art-window-foot"><span>MP4 · AUDIO INCLUDED</span><i /><span>01—04</span></div>
              </div>
              <div className="art-label art-label-bottom"><span className="art-signal" /> ONE LINK. ONE FILE.</div>
            </motion.div>
            <div className="hero-copy">
              <motion.div className="eyebrow" initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={animation}>
                <span className="pulse-dot" /> VIDEO, YOUR WAY
              </motion.div>
              <motion.h1 className="hero-title" initial="hidden" animate="visible" variants={{ hidden: {}, visible: { transition: { staggerChildren: reduce ? 0 : 0.1, delayChildren: 0.04 } } }}>
                <motion.span variants={{ hidden: { opacity: 0, y: 18 }, visible: { opacity: 1, y: 0 } }} transition={animation}>Keep the</motion.span>
                <motion.span variants={{ hidden: { opacity: 0, y: 18 }, visible: { opacity: 1, y: 0 } }} transition={animation}>good stuff.</motion.span>
              </motion.h1>
              <motion.p initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ ...animation, delay: 0.12 }}>
                Save videos from the places you watch them. Choose a quality and get one MP4 with audio included.
              </motion.p>
              <motion.a className="hero-link" href="#grab" whileHover={reduce ? undefined : { y: -2 }} whileTap={reduce ? undefined : { scale: 0.98 }}>Paste a link <ArrowDown size={16} /></motion.a>
              <div className="hero-platforms"><span>YOUTUBE</span><i /> <span>INSTAGRAM</span><i /> <span>1,000+ SITES</span></div>
            </div>
          </div>
          <div className="hero-frame-foot"><span>01 <i>—</i> PASTE</span><span>MP4 OUTPUT <i>·</i> AUDIO INCLUDED</span><span>SCROLL TO START <ArrowDown size={12} /></span></div>
        </section>

        <section className="grab-section" id="grab">
          <div className="grab-heading">
            <span className="section-kicker">01 <i>/</i> GET STARTED</span>
            <h2>Paste your link.</h2>
            <p>We’ll find the available video qualities for you.</p>
          </div>
          <motion.div
            className="url-panel"
            initial={{ opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            transition={animation}
          >
            <div className="url-row">
              <Play className="url-icon" size={17} />
              <input
                ref={field}
                aria-label="Video URL"
                type="url"
                inputMode="url"
                autoComplete="url"
                autoCapitalize="none"
                autoCorrect="off"
                spellCheck={false}
                enterKeyHint="go"
                placeholder="Paste a video link here..."
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    analyze();
                  }
                }}
              />
              <button className="analyze-btn" onClick={analyze} disabled={loading}>
                {loading ? <><LoaderCircle className="spin" size={17} /> Checking</> : <>Analyze <ArrowRight size={17} /> </>}
              </button>
            </div>
            <div className="url-foot">
              <div className="site-list"><span>YouTube</span><i /><span>Instagram Reels</span><i /><span>TikTok</span><span className="site-more">and 1,000+ supported sites</span></div>
              <label className="playlist-toggle">
                <input type="checkbox" checked={showPlaylist} onChange={(e) => setShowPlaylist(e.target.checked)} />
                <span className="toggle-track" />
                <span>Analyze playlist</span>
              </label>
            </div>
          </motion.div>

          {error && <motion.div className="error-banner" initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} role="alert">
            <span>{error}</span><button onClick={analyze}><ArrowRight size={14} /> Try again</button>
          </motion.div>}

          {loading && <div className="skeleton" aria-label="Analyzing video">
            <div className="skeleton-thumb shimmer" /><div className="skeleton-lines"><i className="shimmer" /><i className="shimmer" /><i className="shimmer" /></div>
          </div>}

          <AnimatePresence>
              {data && <motion.div className="results" layout initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: 10 }} transition={animation}>
              <div className="video-summary">
                <div className="thumb-wrap">{data.thumbnail ? <img src={data.thumbnail} alt="Video thumbnail" /> : <div className="thumb-fallback"><Film size={28} /></div>}<span className="duration">{formatDuration(data.duration)}</span></div>
                <div className="video-meta"><div className="video-kicker"><span className="live-indicator" /> VIDEO FOUND {data.isPlaylist && <span className="playlist-badge">Playlist · {data.playlistCount || 'multiple'}</span>}</div><h2>{data.title}</h2><p>{data.uploader || 'Source channel'} <span>·</span> {formatDuration(data.duration)}</p></div>
                <button className="reset-btn" aria-label="Analyze another link" onClick={() => { setData(null); setProgress(null); setError(''); }}><X size={18} /></button>
              </div>

              {!!data.playlistItems?.length && <div className="playlist-list"><div className="playlist-list-head"><span>PLAYLIST</span><span>{data.playlistItems.length} videos</span></div>{data.playlistItems.map((item, index) => <div className="playlist-row" key={`${item.title}-${index}`}><span className="playlist-index">{String(index + 1).padStart(2, '0')}</span><span className="playlist-title">{item.title}</span><span className="playlist-duration">{formatDuration(item.duration)}</span></div>)}</div>}

              <div className="result-heading"><div><span className="section-kicker">02 <i>/</i> CHOOSE A DOWNLOAD</span><h3>Available formats</h3></div><span className="source-badge"><Sparkles size={13} /> MP4 · audio included</span></div>
              <div className="tabs" role="tablist"><button role="tab" aria-selected={tab === 'video'} className={tab === 'video' ? 'active' : ''} onClick={() => setTab('video')}><FileVideo2 size={16} /> Video <span className="tab-count">{data.qualities.length}</span></button><button role="tab" aria-selected={tab === 'audio'} className={tab === 'audio' ? 'active' : ''} onClick={() => setTab('audio')}><AudioLines size={16} /> Audio <span className="tab-count">{data.audioOptions.length + 3}</span></button></div>
              <AnimatePresence mode="wait"><motion.div className="quality-grid" key={tab} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -6 }} transition={{ duration: 0.2 }}>
                {tab === 'video' ? data.qualities.map((q, i) => <motion.article className={`quality-card ${i === 0 ? 'best' : ''}`} key={q.height} style={{ '--card-delay': `${i * 65}ms` } as React.CSSProperties} initial={reduce ? undefined : { opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ ...animation, delay: reduce ? 0 : i * 0.055 }} whileHover={reduce ? undefined : { y: -4 }} whileTap={reduce ? undefined : { scale: 0.99 }}>
                  <div className="card-top"><span className="resolution">{q.label}</span>{i === 0 && <span className="best-badge"><Sparkles size={11} /> BEST QUALITY</span>}</div>
                  <div className="card-specs"><span><Film size={13} />{q.container}</span><span>{q.fps || '—'} FPS</span>{q.hdr && <span className="hdr">HDR</span>}</div>
                  <div className="codec-row"><span>{q.codec.split('.')[0].toUpperCase()}</span><span>{q.sizeLabel || 'Size varies'}</span></div>
                  <button className="download-btn" onClick={() => startDownload('video', q.height, audioFormat, q.formatId)} disabled={!!running}><Download size={15} /> Download <ArrowRight size={14} /></button>
                </motion.article>) : <>
                  {data.audioOptions.map((a, i) => <article className={`quality-card audio-card ${i === 0 ? 'best' : ''}`} key={`${a.format}${i}`}>
                    <div className="card-top"><span className="resolution audio-resolution"><Music2 size={18} />{i === 0 ? 'Original audio' : a.format}</span>{i === 0 && <span className="best-badge"><Sparkles size={11} /> SOURCE</span>}</div>
                    <div className="card-specs"><span><AudioLines size={13} />{a.codec}</span><span>{a.bitrate ? `${a.bitrate} kbps` : 'Best bitrate'}</span></div>
                    <div className="codec-row"><span>{a.sizeLabel || 'Size varies'}</span><span>Audio only</span></div>
                    <button className="download-btn" onClick={() => startDownload('audio', undefined, 'original')} disabled={!!running}><Download size={15} /> Download <ArrowRight size={14} /></button>
                  </article>)}
                  {[{ format: 'MP3', detail: '320 kbps · Universal' }, { format: 'WAV', detail: 'Lossless · Editing' }, { format: 'FLAC', detail: 'Lossless · Compact' }].map((opt) => <article className="quality-card audio-card" key={opt.format}>
                    <div className="card-top"><span className="resolution audio-resolution"><Music2 size={18} />{opt.format}</span></div>
                    <div className="card-specs"><span><AudioLines size={13} />{opt.detail}</span></div>
                    <div className="codec-row"><span>Converted on export</span><span>Audio only</span></div>
                    <button className="download-btn" onClick={() => startDownload('audio', undefined, opt.format.toLowerCase())} disabled={!!running}><Download size={15} /> Download <ArrowRight size={14} /></button>
                  </article>)}
                </>}
              </motion.div></AnimatePresence>

              {progress && <motion.div className={`progress-card ${progress.status}`} initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }}>
                <div className="progress-head"><span className="progress-icon">{progress.status === 'ready' ? <Check size={16} /> : progress.status === 'error' ? <X size={16} /> : <LoaderCircle className="spin" size={16} />}</span><div><strong>{progress.status === 'ready' ? 'Your file is ready' : progress.status === 'error' ? 'Download paused' : progress.status === 'cancelled' ? 'Download cancelled' : `Preparing your ${lastDownload.mode}`}</strong><small>{progress.error || progress.stage}</small></div>{running && <button className="cancel-btn" onClick={cancel}>Cancel</button>}{progress.status === 'error' && <button className="cancel-btn" onClick={() => startDownload(lastDownload.mode, lastDownload.height, lastDownload.audioFormat, lastDownload.formatId)}>Try again</button>}</div>
                <div className="progress-track"><motion.div className="progress-fill" initial={{ width: 0 }} animate={{ width: `${progress.percent ?? 14}%` }} /></div>
                <div className="progress-foot"><span>{progress.percent != null ? `${Math.round(progress.percent)}%` : progress.stage}</span><span>{progress.speed}{progress.eta ? ` · ${progress.eta} left` : ''}</span></div>
                {progress.status === 'ready' && <div className="success-note"><Check size={14} /> MP4 ready · video and audio included</div>}
              </motion.div>}
              <div className="quality-note"><ShieldCheck size={15} /><span>Private processing. Temporary files are removed after delivery.</span></div>
            </motion.div>}
          </AnimatePresence>
        </section>

        {!data && <section className="how-section" id="how"><span className="section-kicker">A SIMPLE FLOW</span><p>Paste a link <i>→</i> choose a quality <i>→</i> download one MP4.</p></section>}
        <section className="faq-section" id="faq"><div className="faq-heading"><span className="section-kicker">GOOD TO KNOW</span><h2>Quick answers.</h2></div><div className="faq-grid">
          <details><summary>Which sites work with GrabFlow?<ChevronDown size={17} /></summary><p>GrabFlow uses yt-dlp, which supports video links from thousands of public sites, including YouTube and Instagram Reels.</p></details>
          <details><summary>Does the video include its audio?<ChevronDown size={17} /></summary><p>Yes. Video downloads are delivered in one MP4 with video and audio together. Audio-only formats are available in the Audio tab.</p></details>
        </div></section>
      </main>

      <footer className="site-footer"><Brand footer /><span className="footer-tag">Keep what you came for.</span><div className="footer-links"><a href="#privacy">Privacy</a><button onClick={() => setCookiePrefs(true)}>Cookie settings</button><a href="mailto:hello@grabflow.app">Contact</a><a href="https://github.com" aria-label="GitHub"><Github size={15} /></a></div></footer>
      <div className="legal-copy" id="privacy">Links are used only to retrieve media. Temporary downloads are removed after delivery.</div>

      {!cookie && <div className="cookie-banner"><div className="cookie-copy"><ShieldCheck size={18} /><div><b>Your privacy matters</b><span>Necessary storage only. No ads or analytics.</span></div></div><div className="cookie-actions"><button className="cookie-custom" onClick={() => setCookiePrefs(true)}>Settings</button><button className="cookie-reject" onClick={() => consent('necessary')}>Only necessary</button><button className="cookie-accept" onClick={() => consent('all')}>Accept</button></div></div>}
      {cookiePrefs && <div className="modal-backdrop" role="presentation" onClick={() => setCookiePrefs(false)}><div className="cookie-modal" role="dialog" aria-modal="true" aria-labelledby="cookie-title" onClick={(e) => e.stopPropagation()}>
        <button className="modal-close" aria-label="Close" onClick={() => setCookiePrefs(false)}><X size={18} /></button><span className="section-kicker">YOUR PREFERENCES</span><h2 id="cookie-title">Cookie settings</h2><p>Choose which optional settings GrabFlow may store in this browser.</p>
        <label className="pref-row"><span><b>Necessary</b><small>Required for core app settings</small></span><input type="checkbox" checked disabled /></label>
        <label className="pref-row"><span><b>Preferences</b><small>Remember optional choices</small></span><input type="checkbox" checked={preferences.preferences} onChange={(e) => setPreferences((value) => ({ ...value, preferences: e.target.checked }))} /></label>
        <label className="pref-row"><span><b>Analytics</b><small>No analytics service is connected</small></span><input type="checkbox" checked={preferences.analytics} onChange={(e) => setPreferences((value) => ({ ...value, analytics: e.target.checked }))} /></label>
        <button className="analyze-btn save-cookies" onClick={() => consent('custom')}>Save preferences <Check size={16} /></button>
      </div></div>}
    </div>
  );
}

export default App;
