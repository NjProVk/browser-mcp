# Profiles and fingerprint protection

A profile is a reproducible set of settings. It does not fully emulate a different
laptop, OS, GPU, or audio device. Changing the seed changes the protected hashes.
The physical renderer and some capabilities remain those of the host system.

## Usage

```python
from easybrowser import Browser

with Browser(privacy="extended", seed="laptop-001", cleanup=True) as browser:
    with browser.open("https://example.com") as page:
        print(page.evaluate("document.title"))
    print(browser.worker_errors)
```

`privacy=True` enables the standard consistent profile. `privacy="extended"` also changes Canvas, Audio,
and WebGL readbacks and restricts two APIs that expose local data.
Math remains native unless explicitly enabled. These options apply to browser
rendering. HTTP mode does not run JS.

For 100 sessions, use a separate seed for each:

```python
sessions = [pool.session(privacy="extended", seed=f"identity-{i}", proxy=proxy)
            for i, proxy in enumerate(proxies)]
```

The same seed and configuration produce the same settings. By default, noise also
depends on the origin. Site A and site B see different changes. A page and its
same-origin workers see the same changes. Repeated reads generate no new randomness.
`partition_noise=False` removes origin-based partitioning. Opaque origins and data URLs have separate semantics.

## Workers

Before the fix, the page could report 4 cores, 8 GB, and Intel WebGL, while a worker
reported 16 cores, 32 GB, and NVIDIA. navigator.languages could also include the
HTTP parameter `;q=0.9`. CDP now receives languages without HTTP weights. The
Accept-Language header keeps those weights.

Dedicated, module, nested, shared, and service workers are paused when created.
They receive the profile and resume before user code runs. This works without `Runtime.enable`.
WorkerNavigator, WebGL, and protection wrappers are configured in the relevant
context. Each pool session keeps its own profile. Worker requests use Chromium's
standard network context.

As of 0.4.1, the browser also attaches automatically to Chromium's out-of-process iframes
(OOPIF). Before their first script runs, they receive the same UA/Client Hints, languages,
time zone, CPU, memory, and WebGL profile as the main document. Their child workers are
initialized recursively. Local tests also cover nested iframes, repeated navigation,
and different profiles in one pool. The main window's viewport dimensions are not
applied to each iframe. If setting the locale again in a shared renderer produces an
error, that case is handled separately. The child frame inherits its profile's locale.

Tests cover CPU, memory, languages, UA, platform, time zone, WebGL, and matching
Canvas, WebGL, and Math readbacks between a page and a dedicated worker. Errors,
including OOPIF profile errors, are available in `browser.worker_errors` while the browser is running.
On error, the worker or iframe resumes so the page is not left blocked.
An error is never reported as a success.

Coverage is partial for AudioWorklet and for separate windows opened automatically.
Site-specific JS, API responses, and bot-test results are left intact.

## Canvas and WebGL

`canvas_noise=True` changes a small subset of low-order RGB bits during 2D Canvas readback.
It covers getImageData, toDataURL, toBlob, OffscreenCanvas.convertToBlob, and transferToImageBitmap.
The changes are repeatable and idempotent. Repeated reads and PNG round trips do
not accumulate noise. Transparent pixels stay transparent. Hashes of images with
text and emoji change along with the image. The actual emoji font and CSS metrics
stay the same.

The processing limit is 4 194 304 pixels. Larger surfaces use native behavior.
The protection incurs the cost of copying pixels at readback time.

WebGL vendor and renderer values are consistent between the page and its workers.
`webgl_noise=True` changes standard RGBA/UNSIGNED_BYTE readPixels calls on the default framebuffer
and WebGL Canvas exports. Tests confirm that pixel orientation is consistent with
PNG exports. PBOs, nonstandard formats, custom framebuffers, WebGPU, and the driver
are outside the scope of emulation. Avoid selecting a Metal renderer on a Direct3D
system. Changing the renderer string alone leaves the shader backend intact.

## Audio

`audio_noise=True` changes a small number of low-order bits in finite, nonzero Float32 samples.
It covers AudioBuffer.getChannelData, copyFromChannel, and the float methods in
AnalyserNode. This affects typical OfflineAudioContext fingerprints that read
AudioBuffer. Repeated reads and partial copies return the same values. Silence
stays silent.

The actual AudioBuffer samples change on readback. Applications that process audio
with exact values may notice the changes. Emulation does not fully cover the device
sample rate, latency, device names, DSP, or AudioWorklet.

## Math Hash

```python
from dataclasses import replace
from easybrowser import Browser, Fingerprint

profile = Fingerprint.generate("laptop-001", protection="extended")
profile = replace(profile, math_noise=True)
with Browser(fingerprint=profile) as browser:
    pass
```

`math_noise` is disabled by default, including in extended mode. When enabled, it changes
one low-order bit in results from selected transcendental Math functions. Zeros,
integer results, NaN, infinities, constants, and Math.random are preserved. Workers
use the same profile. These changes to computed values can break exact numerical
checks and can themselves be detected. Math Hash cannot serve as a personal ID
because many devices may share the same function implementations. An individual
Math hash can occur on multiple devices.

## Real fonts and emoji

On Linux, the process can use its own Fontconfig configuration:

```python
from easybrowser import AsyncBrowserPool, FontPreferences

fonts = FontPreferences(
    directories=("/srv/fonts/family-a",),
    sans_serif=("Noto Sans",), serif=("Noto Serif",),
    monospace=("Noto Sans Mono",), emoji=("Noto Color Emoji",),
)
pool = AsyncBrowserPool(font_preferences=fonts, processes=2, max_pages=8)
```

This requires real font files in existing directories. The package does not bundle
or download them. When directories are supplied, the configuration lists only
those directories. Otherwise, it includes the system fonts.conf and adds font
family preferences. The cache is stored in the temporary directory.

Fonts are configured per process or pool. Different sets of native fonts require
separate processes or pools. This changes actual glyphs and metrics, including
emoji if the required font is present. On Windows, testing covered only the XML
generator. Test your Linux and Chromium combination on your own server.

The option is unsupported on Windows DirectWrite and macOS and raises
NotImplementedError. Arbitrary native font and emoji substitution on Windows is
unimplemented. JavaScript overrides of document.fonts alone cannot emulate the
entire set of fonts.

In extended mode, `font_policy="block_local_access"` blocks queryLocalFonts with NotAllowedError.
Some fonts can still be detected through layout.

## Keyboard

Many users may share a keyboard layout and its hash. A randomly generated unique
key map would be inconsistent with actual input. In extended mode, `keyboard_policy="block"` blocks
getLayoutMap with NotAllowedError. Standard mode uses `"native"`.
Keyboard events remain native, with no synthetic unique layout.

## Saving profiles

```python
from pathlib import Path
from easybrowser import Fingerprint

path = Path("identity.json")
path.write_text(profile.to_json(), encoding="utf-8")
restored = Fingerprint.from_json(path.read_text(encoding="utf-8"))
```

The JSON stores settings and entropy_seed. It excludes cookies and site data.
Transferring a profile cannot reproduce another computer's rendering exactly.

## Tests

On Windows with Chrome 155, standard and extended modes returned isBot=false on
deviceandbrowserinfo.com, with every displayed flag set to false. A separate run
opened a DataDome article with HTTP 200 after waiting for article h1. These are
individual observations. They leave the exact reason for each DataDome decision
unknown and provide no guarantee for future requests.
External test runs used `block_resources=()` to load all resources.
For example, use `browser.render(url, wait_for="article h1")` to read an article.
`DOMContentLoaded` on an intermediate page is insufficient to tell whether the target article
is ready.

Tests in `tests_engine` cover the API, profile isolation, worker types, reproducible
Canvas, Audio, and Math hashes, PNG export, and WebGL. In a separate run with
100 sessions using workers, 2 Chromium instances and 8 active pages took 8.30 s
on a small local HTML page. The peak summed RSS was about 2214 MiB.
After the run, the active worker session count was 0 and the temporary
directories were removed. Summed RSS counts shared memory more than once.
Measure actual pages separately.

```powershell
uv sync
uv run pytest tests_engine -q
```

JS wrappers do not pretend to be native functions, and they can be detected.
Unsupported readback methods may expose the original data. There is no guarantee against detection.

Sources:

- [Chrome Target/auto-attach](https://chromedevtools.github.io/devtools-protocol/tot/Target/)
- [Fontconfig](https://fontconfig.pages.freedesktop.org/fontconfig/fontconfig-user.html)
- [ECMAScript Math](https://tc39.es/ecma262/multipage/numbers-and-dates.html#sec-math)
- [Keyboard Map](https://wicg.github.io/keyboard-map/)
