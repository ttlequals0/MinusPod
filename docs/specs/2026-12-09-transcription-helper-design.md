# Transcription helper process: Design

PR #1188. Status: built in 2.104.16. Amends the
[Parakeet backend](2026-10-11-parakeet-backend-design.md) design, which loads
the model in-process.

## Intent

Loading a local transcription model freezes the entire gunicorn worker that
does it. On a GPU host, a Parakeet load takes 6 to 7 seconds, and in that time
no thread in the worker runs: HTTP requests, the Podping listener, and
heartbeats all wait. The stall watchdog (`src/stall_watchdog.py`) logs it on
every load.

Cause, checked against onnxruntime 1.24.4: the `initialize_session` binding
never releases the GIL (only `run` does), so creating a session starves every
Python thread in the process. 2.104.15 raised the idle unload default to
1800 seconds, which makes reloads rarer but does not remove the stall.

Unloading today drops a Python reference and
calls `gc.collect()` (`utils/gpu.py:235`), so when VRAM comes back depends on
the allocator, not on MinusPod.

Both go away if the model lives in its own process: the worker's GIL is no
longer involved in a load, and process exit releases GPU memory.

## Goals

- A model load does not stall any thread in a web worker or in the leader.
- Unloading releases GPU memory by process exit, deterministically.
- Both local backends use the same path: Parakeet (onnx-asr on onnxruntime)
  and faster-whisper (ctranslate2), including the Silero VAD session
  that faster-whisper owns.
- The warm model remains warm between chunks and episodes, as today.
- Cancel is finer than today for Parakeet: it stops between 30-second
  windows, not only between chunks.

## Non-goals

- No new setting and no environment variable. No REST API change, so
  `openapi.yaml` and `docs/api-and-webhooks.md` do not change.
- No change to transcription output. For the same audio and settings, segment
  and word timestamps and text are byte-for-byte the same as 2.104.15.
- No change to the pipeline's chunking, retry ladder, failover, GPU admission
  limit, or persisted outcomes.
- No change to the remote backend (`openai-api`).
- No GPU sharing between instances, no second helper, no model pool.

## Anti-goals

- Two resident copies of a model (one in a worker, one in the helper).
- A forked child. A fork inherits the worker's threads, locks, database
  handles, and CUDA state.
- A silent in-process fallback when the helper fails. A helper failure is an
  error, reported and retried through the existing paths.
- A helper that reads the database, the settings, or the data directory.

## Constraints

- Tesla T4 16 GB host (the card `docs/transcription.md` measures on). The GPU
  image runs CUDA 12.x wheels, so any driver at or above 525 works
  (`Dockerfile:124`, `:193`).
- Two gunicorn `gthread` workers with 8 threads each, no preload
  (`gunicorn.conf.py`). The leader worker owns the queue thread; the leader
  lock already guarantees one owner per instance.
- The GPU image is amd64-only. The CPU image is amd64 and arm64, built on native
  runners. The helper must run on all three.
- `.dockerignore` excludes `tests`, `docs`, and most of `scripts`. Both
  Dockerfiles `COPY src/ ./src/`, so the helper must live under `src/`.
- VRAM is shared: two models loaded at once on the T4 must never happen (see
  "Reload and the overlap window").
- `gpu_transcribe_max_concurrent` (1 to 8) allows several decodes at once on
  one model. The helper must keep that working.

## What is verified and what is not

| Claim | Status |
|---|---|
| onnxruntime 1.24.4 `initialize_session` holds the GIL | Verified in the upstream 1.24.4 source (`onnxruntime_pybind_state.cc`: only the `run` bindings release the GIL) |
| The 6 to 7 s stall happens on Parakeet load on a GPU host | Observed: logged by the stall watchdog on each load |
| ctranslate2 `Model` construction holds the GIL | Not verified |
| Idle RSS of an interpreter with `numpy`, `huggingface_hub`, `onnxruntime`, `onnx_asr`, `ctranslate2`, `faster_whisper` imported | Measured: 83 MB (VmRSS 83,304 kB) against 9.6 MB for a bare interpreter, 0.8 s import time with warm caches, repo CPU venv on a dev machine |
| Same figure in the GPU image, on arm64, or with a model loaded | Not measured |
| Helper start time (interpreter plus imports) in the images | Not measured; add to builder tasks |
| Whether run-to-run Whisper float16 output on CUDA is bit-identical | Not measured; the identity check needs a noise floor first |

The reasons to move faster-whisper anyway: one code path, and VRAM freed by
process exit instead of by garbage collection.

## Approaches

| | How | Trade-off |
|---|---|---|
| A. One long-lived helper (chosen) | A child process per instance, started on demand by the leader's queue thread, holds the warm model, killed by the idle unload | Pays one start after each unload. Keeps the warm model. Process exit frees VRAM |
| B. A process per episode | Spawn, load, decode, exit | Pays the load for every episode and loses the warm model |
| C. A separate container | A sidecar service the app calls | Adds a deployment step for every self-hoster |
| D. Create only the session elsewhere | Build the ONNX session in a helper and hand it back | Sessions are process-local and cannot be passed back |

A was chosen; B, C, and D were ruled out for those reasons.

## Decisions

1. Approach A, with both local backends in the helper.
2. Ships in PR #1188 as 2.104.16; 2.104.15 is already built and deployed.
3. The helper is a fresh interpreter started with `subprocess` and
   `python -m transcribe_helper`, registered in
   `utils/subprocess_registry.py`.
4. The parent keeps everything that is not model work.
5. Newline-delimited JSON over stdin and stdout, with stdout isolated from
   library output (see "Protocol").
6. Cancellation is driven by the parent, which owns the database; the helper
   only checks a flag.
7. Any reload replaces the helper: the old one drains and exits, then a new one starts. The helper loads exactly once in its life.
8. Idle unload retires the helper after its running decodes end.
9. No setting and no in-process fallback.
10. Probes go through the helper, and no module in the parent imports a model
    library at import time.
11. The stall watchdog is unchanged and becomes an acceptance check.
12. Parakeet model files are fetched, verified and re-checked in the parent;
    the helper only loads them (see "Model files").
13. A helper that loses its parent exits by itself (see "Process lifetime").

## Design

### Process model

```
leader worker (gunicorn)                       helper (python -m transcribe_helper)
  queue thread / pipeline threads                main thread: request loop
  Transcriber, chunking, ffmpeg, DB              reader thread: stdin, cancel flags
  HelperClient (reader thread, one              decode threads (one per request)
   queue per request id)  --- stdin/stdout --->  model(s), VAD session
```

- At most one helper per instance. It is started on the first local model use
  after process start or after an unload, by a thread that holds the client
  lock. Only the leader's background threads start it: the existing guard in
  `probe_local_transcription` (`run_context.in_background_thread()`) already
  keeps web request threads away from model loads, and that guard remains.
- The helper is a new interpreter, never a fork. The parent runs
  `[sys.executable, '-u', '-m', 'transcribe_helper']` with
  `close_fds=True`, `stdin`, `stdout`, and `stderr` as pipes, `cwd` and
  `PYTHONPATH` set from the package's own location (not from the ambient
  values), and registers the `Popen` with `subprocess_registry.register` so
  `terminate_all` (`main_app/__init__.py:381`) reaches it.
- Concurrency inside the helper: one decode thread per request. Requests include
  an ID, so several decodes share one model as they do today when
  `gpu_transcribe_max_concurrent` is above 1. The GPU admission limiter stays
  in the parent and bounds how many requests are in flight.

### Module layout

| Module | Runs in | Contents |
|---|---|---|
| `src/transcribe_helper/protocol.py` | both | Frame encode and decode, op and error names. Imports only `json` and `dataclasses` |
| `src/transcribe_helper/__main__.py` | helper | `main(backends=None)`: startup, fd isolation, logging setup, request loop. `backends` is an optional mapping of backend name to backend class and defaults to the two real backends |
| `src/transcribe_helper/whisper_backend.py` | helper | `WhisperBackend`: load with compute-type fallback, decode (batched and sequential). Imports `ctranslate2` and `faster_whisper` lazily inside `load` |
| `src/transcribe_helper/parakeet_backend.py` | helper | `ParakeetBackend`: load, `decode_windows`. Imports `onnx_asr` and `onnxruntime` lazily inside `load` |
| `src/transcriber/helper.py` | parent | `HelperClient`: spawn, frame reader, request routing, cancel, terminate; `HelperPipeline` and `HelperModel` proxies |
| `src/parakeet_transcriber.py` | both | Pure functions (windows, words, segments, script filter, file checks) stay. `ParakeetModelSingleton` becomes the parent facade. `decode` becomes the parent entry that calls the client |
| `src/transcriber/local.py` | parent | `WhisperModelSingleton` becomes the parent facade. Admission, idle unload, health, and outcome code unchanged |

The helper imports `config` for constants (`PARAKEET_*`,
`WHISPER_COMPUTE_TYPE_FALLBACK_CHAIN`) and must call no function that reads
settings. A test blocks `database` and `sqlite3` access in the helper process
(see "Tests").

### Protocol

Framing: one JSON object per line (`json.dumps` with `separators` and no
raw newlines), UTF-8, parent to helper on stdin and helper to parent on
stdout. Newline-delimited JSON was chosen over length-prefixed frames because
a reader needs only `readline`, a bad line is skippable for diagnostics, and
JSON already escapes newlines. Python's float repr round-trips exactly, so
timestamps cross the pipe unchanged.

Stdout pollution: a model library may print, and native code writes to fd 1
directly. Before importing anything else, the helper does
`proto = os.fdopen(os.dup(1), 'w')`, then `os.dup2(2, 1)` and
`sys.stdout = sys.stderr`. After that, nothing on fd 1 or in `print` can reach
the protocol channel; it goes to stderr. The parent treats a line on the
protocol channel that is not valid JSON as a protocol error: it kills the
helper and fails the pending requests. Frames above 64 MB are rejected to bound
memory.

Requests (parent to helper), each with `id`:

| op | Fields | Notes |
|---|---|---|
| `load` | `backend` (`local` or `parakeet`), `model`, `device`, `compute_type`, `cpu_threads`, `fallback_cpu_threads`, `device_auto`, `model_dir`, `quantization` | Once per helper life. A second `load` is answered with an `error` frame. Parakeet takes `device`, `model_dir`, and `quantization`; its `workers` count travels in each `decode` |
| `decode` | `mode` (`whisper_batched`, `whisper_sequential`, `parakeet`), `audio_path`, `language` (null means auto), `options` | `options` for Whisper: `beam_size`, `batch_size`, `word_timestamps`, `vad_filter`, `vad_parameters`, `clip_timestamps`. For Parakeet: `workers`, `device` |
| `cancel` | `target` (request ID) | Sets that request's flag; no reply of its own |
| `ping` | none | Answered with `pong`; used by start-up and tests, not by liveness |
| `exit` | none | Finish nothing new, release the model, exit 0 |

Responses (helper to parent), each with the `id` of its request:

| ev | Fields | Notes |
|---|---|---|
| `loaded` | `device`, `compute_type`, `fallback` (null or `{from, reason}`), `providers` | The effective values after the helper's own fallbacks |
| `info` | `language`, `language_probability` | Whisper only, sent before the first segment |
| `segment` | `start`, `end`, `text`, `words` (list of `{word, start, end}`) | Whisper only; one per segment as the generator yields it |
| `progress` | `done_s`, `total_s` | Parakeet, one per finished 30-second window |
| `result` | `segments` | Parakeet only; the full grouped list |
| `done` | none | Whisper stream complete |
| `error` | `kind`, `message`, `exc_type`, `model_file_error`, `auto_cuda_failed` | `kind`: `oom`, `load`, `unavailable`, `cancelled`, `other`. `auto_cuda_failed` is set when an auto device load failed on CUDA and then on the CPU too |
| `pong` | none | |

`error.message` is the original exception text. The parent re-raises it with
that text intact so the existing string classifiers (`'out of memory' in
error_str`, `'cuda' in error_str`) in `Transcriber._transcribe` and
`_transcribe_chunked_local_body` continue to work unchanged.

Audio goes by absolute path. The parent writes the chunk or span with ffmpeg
to its temp directory as today, and the helper (same container, same uid)
reads it. Results go inline: a Whisper segment is a few hundred bytes, and a
Parakeet chunk result is bounded by the chunk length.

Logs: stderr is forwarded to the app logger by a parent thread. The helper
installs a `logging` handler that writes lines of the form
`@log <json {level, logger, msg}>` (newlines in `msg` escaped by JSON). A
line without the prefix (ONNX Runtime, CUDA, a traceback from a crash) is
logged by the parent at WARNING under the `transcriber.helper` logger, with a
bounded count of recent lines kept for the crash message. Forwarded records
go through the parent's handlers, so the existing URL and query-string
redaction applies.

### Parent client

`HelperClient` (one module-level instance behind a lock) provides:

- `ensure_loaded(load_config)`: returns when a helper holds a model for
  `load_config`; spawns and sends `load` when not; restarts the helper when
  `load_config` differs from the one it holds, when `_needs_reload` is set, or
  when the effective device changed. On `loaded` it records the effective
  device, compute type, and model name, and calls `note_auto_cuda_failure()` in
  the parent when `fallback` is set (that flag is per-process state in
  `config.py:1903`, so the helper cannot set it).
- `decode_whisper(mode, path, language, options)`: returns `(segments,
  info)` with the same shape as `BatchedInferencePipeline.transcribe`: a
  generator of simple objects with `.start`, `.end`, `.text`, and `.words`
  (each with `.word`, `.start`, `.end`), and an `info` with `.language` and
  `.language_probability`. Closing the generator early sends `cancel`.
- `decode_parakeet(path, language, workers, device, on_progress)`: returns the segment list; `on_progress` receives each window's progress frame.
- `terminate(reason)`: see "Process lifetime".

A reader thread per helper parses stdout lines and puts each frame on the
queue of its request ID. A consumer waits on its queue with a timeout of
`CONSUMER_POLL_SECONDS` (2.0 s, `transcriber/helper.py`); on each
timeout, and on elapsed time when frames arrive faster than that, it runs
`run_context.raise_if_cancelled()`, checks the run deadline through the same
call, and checks that the helper process is alive. A request older than the
processing hard timeout (or 60 seconds for the start-up `ping`) kills the
helper, so a single request cannot outlive the cap. If the helper exits, the reader thread posts an exit
sentinel to every pending queue.

Keeping the proxy shape means that the Whisper decode loop in
`Transcriber._transcribe` (`__init__.py:987` to `1100`: cancel check, stage
progress, foreign-language flagging, hallucination filter, logging) remains as
it is. The only change there is where the generator comes from.

### What changes, function by function

| Today | After |
|---|---|
| `local.py:35-39` module-level `import ctranslate2`, `faster_whisper`, and `_LOCAL_IMPORT_ERROR` | Removed. Availability is `importlib.util.find_spec` for both packages, the way `parakeet_available` already works (`parakeet_transcriber.py:61`). A package that is present but broken surfaces from the helper as `error.kind = unavailable`, mapped to `LocalTranscriptionUnavailableError` |
| `WhisperModelSingleton.get_instance` (`local.py:408`), `_create_base_model` (`:375`), `_raise_if_load_oom` (`:313`) | Moved to `WhisperBackend.load` in the helper, logic unchanged: device resolution via `ctranslate2.get_cuda_device_count()`, `auto` compute type, float16 fallback chain, auto device CUDA-to-CPU fallback, `cpu_threads` on CPU only. `fallback_cpu_threads` comes from the parent because the CPU fallback currently reads the database (`settings._get_whisper_cpu_threads()` at `:441` and `:462`) |
| `WhisperModelSingleton.get_configured_model`, `mark_for_reload`, `unload_model`, `is_loaded`, `get_current_model_name`, `get_batched_pipeline`, `get_instance` | Stay on `local.WhisperModelSingleton` as the parent facade. `get_instance` returns `(HelperModel, HelperPipeline)` after `ensure_loaded`. `unload_model` calls `HelperClient.terminate`. `is_loaded` is true while a helper is alive with a model |
| `parakeet_transcriber.ParakeetModelSingleton` (`:453`) and `_load` (`:486`) | Facade in the parent with the same methods. The `onnx_asr`, `onnxruntime`, `preload_dlls`, provider choice, and `_warn_on_cpu_fallback` parts move to `ParakeetBackend.load` |
| `parakeet_transcriber.decode` (`:707`) | The name stays as the single parent entry point and calls `HelperClient.decode_parakeet`. The old body moves to `decode_windows(model, wav_path, language, workers, device, cancelled, on_window)` in the helper. Window planning, merge, script filter, and grouping run in the helper because per-window calls would cross the pipe with raw audio |
| `_decode_workers` (`:686`) | Takes `device` as a parameter; it called `resolve_whisper_device()`, which reads settings |
| `_fetch_model_files`, `_recheck`, `_start_recheck`, `_flock`, `_restore_backup` | Stay in the parent (see "Model files") |
| `Transcriber._transcribe` Whisper branch (`__init__.py:933-1100`) | Unchanged shape. `model.transcribe(...)` is `HelperPipeline.transcribe`. The retry loop's `unload_model()` at `:971` restarts the helper |
| `Transcriber._transcribe` Parakeet branch (`:925`) | Unchanged shape. Calls `parakeet_transcriber.decode` |
| `Transcriber._decode_sequential` (`:443`) | Unchanged shape. `local.WhisperModelSingleton.get_instance()` gives a `HelperModel`; `model.transcribe(path, language, beam_size=5, word_timestamps=True, vad_filter=False)` sends `mode = whisper_sequential` |
| `transcribe_span_no_vad` (`:524`), `repair_gaps` (`:589`), `_retry_with_language_detection` (`:490`), the tail and hole callers in `main_app/pipeline/transcribe.py:52,63`, `verification_pass.py:228,234` | No change. They reach the model only through `_transcribe_sequential` and `transcribe_chunked` |
| `probe_local_transcription` (`local.py:271`) | The Whisper probe wrote an in-memory WAV to `model.transcribe`; it now writes the same bytes to a temp file as the Parakeet probe already does, and goes through the client. Availability and the deferral to the background thread are unchanged |
| `clear_gpu_memory` (`utils/gpu.py:235`) | Unchanged in the parent, where it is a harmless `gc.collect()`. The helper runs `gc.collect()` after every decode request and before exit, which is all the function does today |
| `_unload_local_models` (`local.py:148`) | Calls `terminate()` for whichever backend the helper holds. Its three call sites (`__init__.py:1147`, `:1541`, `:1709`) and `main_app/pipeline/failure.py:101` keep the call |
| `unload_whisper_if_idle` (`local.py:158`) | Unchanged. Its guards are `_local_decode_count`, `_last_local_decode_at`, and `_idle_local_probe`, all parent state |
| `_transcribe_chunked_local_body` warm-up (`__init__.py:1574-1576`) | Unchanged. `get_instance()` runs `ensure_loaded`, so the first chunk's ffmpeg prefetch still overlaps the load. The queue thread waits on a pipe, not on a GIL stall |
| `chunking.calculate_optimal_chunk_duration` (`chunking.py:317`) | Unchanged. `is_loaded()` is the facade's answer |
| `provider_phases._mark_whisper_for_reload` (`api/settings/provider_phases.py:58-61`) | Unchanged. It runs in whichever worker took the request, so it flags only that process. The leader still sees a settings change because `ensure_loaded` compares the full load config on every use |

### State

Parent-side bookkeeping (replaces the class attributes on the singletons):

| State | Today | After |
|---|---|---|
| Loaded flag | `_instance`, `_base_model` not None | Helper alive and `loaded` received |
| Model name | `WhisperModelSingleton._current_model_name` | Set from `loaded` |
| `_load_config` | Class attribute, compared on each use | Kept in the client, compared on each use |
| `_needs_reload` | Class attribute | Same, on the facade |
| `_loaded_device` (Parakeet) | Class attribute | Part of the stored load config |
| Idle clock, decode count, probe flag, admission limiter | `local.py` globals | Unchanged |
| Last outcome, batch-size ceiling | `local.py` and settings rows | Unchanged |
| Parakeet fetch throttles (`_last_failed_check`, `_updates_off`, `_downloads_started`, `_rechecks_running`) | `parakeet_transcriber.py` globals | Unchanged, now in the parent, so they survive a helper restart |
| `_auto_cuda_failed` | `config.py` per-process event | Parent only, set from `loaded.fallback` |

Helper-side state: the loaded model objects, the Silero VAD session inside
faster-whisper, per-request cancel flags, and the `_logged_workers` figure for the
Parakeet CPU log line. Nothing else survives a helper restart.

### Environment and configuration reaching the helper

- Environment: the helper inherits `os.environ` at spawn. That includes
  `LD_LIBRARY_PATH` (set in the Dockerfile at `:208`), `HF_HOME` and
  `HUGGINGFACE_HUB_CACHE` (`:198`, `:199`), `CUDA_VISIBLE_DEVICES`, and the
  `ORT_LOG_LEVEL`, `HF_HOME`, and `XDG_CACHE_HOME` defaults that
  `transcriber/__init__.py:62-72` sets at import time, since those mutate the
  parent's `os.environ` before any spawn. A test pins that these keys reach
  the child.
- `WHISPER_DEVICE` is not read by the helper. The parent resolves the device
  (saved setting over environment, `resolve_whisper_device`) and sends it in
  `load`, together with `device_auto`, so the helper's CUDA-to-CPU fallback
  applies only under `auto`.
- Compute type, model, CPU threads, and Parakeet workers come from the parent's
  settings reads, in the `load` and `decode` requests. The helper never
  opens the database.
- Data directory and model cache: the helper uses the absolute `model_dir`
  from `load` for Parakeet, and the inherited `HF_HOME` for faster-whisper,
  which downloads its model inside the `WhisperModel` constructor. The model
  guard (`tests/model_guard.py`) already lists that boundary.
- Logging: the helper configures its own handler (above) and ignores
  `LOG_FORMAT`; the parent's handlers format the forwarded records.
- Signals: the helper ignores SIGINT and exits on SIGTERM after releasing the
  model.

### Cancellation

- The parent owns the database, so the parent detects a cancel. While a
  consumer waits on its queue, it runs `run_context.raise_if_cancelled()` every
  2.0 s, as the Whisper loop does today.
- On a cancel, the parent sends `cancel` for that request ID and keeps waiting
  for the `error` frame with `kind = cancelled`.
- The helper checks the flag between Whisper segments (the batched pipeline
  yields after each batch, so this is no coarser than the current check) and
  before each Parakeet 30-second window, including windows queued in the CPU
  thread pool.
- If the helper has not answered within the grace period (5 seconds) and the
  canceled request is the only work in flight, the parent kills it (SIGKILL),
  and the next decode starts a new one. When other requests are live, the
  canceled one is abandoned, and the helper continues to run for the others. A decode inside onnxruntime `run`
  or ctranslate2 cannot be interrupted, so the bound is one window or batch
  decode time plus the grace; the real figure is not measured and is an
  acceptance item. The processing hard timeout uses the same path: the run's
  deadline is checked inside the shared cancel check, so the consumer's
  2-second wake-up raises it.
- During a model load, the helper's reader thread cannot run when the load
  holds the GIL (the very behavior that motivates this spec), so a cancel
  that arrives during a load is not read until the load ends. The parent does
  not wait: a cancel during a load kills the helper immediately.

### Out of memory and crashes

| Event | Parent action |
|---|---|
| `error.kind = oom` on a decode | Raise with the original text. The existing handlers halve the batch size, call `unload_model()` (which terminates the helper), reload (new helper, clean VRAM), and retry; after three tries, the chunk loop halves the chunk size |
| `error.kind = oom` on `load` | Only a Whisper CUDA load that runs out of memory: `ModelLoadError` with the "could not be loaded on the GPU at any precision" wording. Any other Whisper load failure keeps its own text and type |
| `error.kind = load` | Parakeet load failure: `ModelLoadError`; the failover trigger and local-transcription outcome apply as today. For a Parakeet file error (`model_file_error`), the parent calls `_discard_record` as `_load` does now |
| `error.kind = unavailable` | `LocalTranscriptionUnavailableError` |
| Helper exits during a decode | The pending requests raise `HelperCrashedError(RuntimeError)` with the exit code or signal and the last 20 stderr lines (each truncated to 500 characters), which go to the log, not the message. A chunk fails like any other non-OOM chunk error: `_transcribe` records `failed`, calls `_unload_local_models()`, returns None, and the chunk loop tolerates it up to its existing limit. The next chunk starts a new helper |
| Helper exits during `load`, or cannot be spawned | `ModelLoadError`. There is no automatic retry loop; the next transcription tries once more, as a failed in-process load does today |
| Protocol error (bad JSON, oversized frame, unknown ID) | Kill the helper, same as a crash |

The failure classifier reads the exception type, not its text, before any
message pattern: `HelperCrashedError` and the hard-timeout error are transient,
and `ModelLoadError` is transient. Crash, timeout, and shutdown messages
therefore need no careful wording. A helper that crashes on every attempt ends
`permanently_failed` at `MAX_EPISODE_RETRIES` (4 failed attempts).

### Process lifetime

- Idle unload: `unload_whisper_if_idle` decides as today, under
  `_idle_local_probe`, which holds every admission permit and refuses while a
  decode is active. It then calls `terminate('unload')`, which returns immediately
  and marks the helper retiring. The helper takes no new request; when its last
  running request ends, a separate thread stops it: send `exit`, wait 5 seconds,
  SIGTERM, wait 5 seconds, SIGKILL; reap the process; close the pipes.
  GPU memory is released when the process is gone. `terminate` returns False
  without effect when a load is in flight.
- The idle unload must not end a helper that is still loading or downloading.
  A helper counts as busy from spawn until its `loaded` reply and during
  every in-flight request, and `unload_whisper_if_idle` refuses while it is
  busy. Today, a load inside a transcription is already covered: the whole
  local body runs under `_local_decode_activity` (`transcriber/__init__.py:1485`),
  so `_local_decode_count > 0` makes the unload return early
  (`local.py:163`), and a probe load runs under `_idle_local_probe`
  (`local.py:289`). The existing guards are kept, and extended if the code
  shows a load path outside them. A spawned helper that has not sent
  `loaded` is not `is_loaded()`, so the unload also skips it
  (`local.py:160`).
- Graceful shutdown: the app's shutdown calls `terminate('shutdown')`, which
  kills the helper immediately and is final: the client rejects every later load
  and decode. The registry's `terminate_all` also sends SIGTERM and then
  SIGKILL after its timeout. The helper exits on SIGTERM.
- Parent death: a gunicorn timeout kill is SIGKILL, which skips
  `terminate_all`. The helper therefore exits when stdin reaches end of file
  (its reader thread sees it), so an orphan cannot hold VRAM. A new leader
  starts its own helper; for a few seconds, an old helper may still be
  releasing memory.
- Reload and the overlap window: the parent never starts a second helper while
  one is alive. A reload, device change, or model switch marks the old helper
  retiring and waits for it to be reaped before spawning, so two models are
  never resident at once. Running decodes finish first. A caller holding a
  handle to the old helper is resubmitted up to 3 times against the new one.
  The helper is killed immediately only for the hard deadline, a crash, a protocol
  error, a cancel that is the only work in flight and does not stop within the
  grace, and shutdown.
- Start cost: a helper start pays interpreter start, the library imports, and
  the model load. The imports alone were 0.8 s warm in the CPU venv; the
  total in the images is not measured.

### Model files (Parakeet)

Downloads and integrity checks run in the parent, in the thread that calls
`ensure_loaded`, before `load` is sent. This covers `_fetch_model_files`, the
record files, `_restore_backup`, the disk-space check, and `_start_recheck`.

Reasons:

- The throttles and the update-off set are per-process state. In the parent,
  they survive a helper restart. In the helper, an idle unload would reset
  them and make a host with no network retry the probe on every start.
- The background re-check downloads a replacement revision (about 2.5 GB on
  the GPU image) that can outlast the idle time. In the helper, an idle
  unload would kill it mid-download. In the parent, it finishes on its own.
- A download is network and disk bound and releases the GIL, so it does not
  cause the stall. It also keeps `huggingface_hub` out of the helper.
- The file lock is `flock`, which works across processes. The helper takes the
  shared lock around `onnx_asr.load_model` (it only reads), the parent
  re-check takes the exclusive lock to swap, and `_start_recheck` runs after
  the `loaded` reply, as it does now after the load.

faster-whisper downloads inside the `WhisperModel` constructor, so its
download runs in the helper. Splitting it would require `faster_whisper.utils`
in the parent, which breaks the import rule. The difference is accepted.

### GPU memory probing

`utils/gpu.py` queries NVML for device-wide free and used memory and does not
create a CUDA context, so it reads correctly from the parent while the helper
holds the model. Nothing changes in `get_available_memory_gb`,
`get_gpu_memory_info`, `get_gpu_device_name`, or the chunk sizing that uses
them (`chunking.py:310-317`). The "resident model's weights are already out of
the free figure" rule continues to use `is_loaded()`. The "GPU memory after model
load" log line moves into the helper's `loaded` handling in the parent, which
reads NVML after the reply.

`ctranslate2.get_cuda_device_count()` is the one CUDA call in the parent
today. It moves into the helper with the load.

### Health and probes

- `get_local_transcriber_health` and `/system/status` read the persisted last
  outcome and `local_transcription_available`; they never touch a model, so
  they do not start a helper. Availability becomes the `find_spec` check.
- `probe_local_transcription` (called by the failover probe runner,
  `failover.py:632`) decodes a 1-second probe WAV through the helper, only
  inside `_idle_local_probe` and only on the background thread, as now.
- `failover.is_configured` (`failover.py:95,128`) uses
  `local_transcription_available`, now import-free.
- The settings page, the `/health` endpoint, and the failover probe request
  path need no change beyond that.

### Imports that must leave the parent

| Import | Where | Action |
|---|---|---|
| `import ctranslate2`, `from faster_whisper import WhisperModel, BatchedInferencePipeline` | `src/transcriber/local.py:35-36` | Remove. Type annotations on `get_instance` and `get_batched_pipeline` change to the proxy types |
| `import onnx_asr`, `import onnxruntime` | `src/parakeet_transcriber.py:489-490`, inside `_load` | Move to `ParakeetBackend.load` |
| `import numpy` | `src/parakeet_transcriber.py:21` | Allowed in the parent; the helper path needs it for `read_wav_float32`, and the parent no longer calls that |
| `from huggingface_hub import ...` | `parakeet_transcriber.py:327,383`, lazy | Stays lazy, in the parent |
| `scripts/check_image_runtime.py:38` module list | image check | Keep; add the helper check below |

A test imports the parent's modules in a clean interpreter and asserts that
none of `onnxruntime`, `onnx_asr`, `faster_whisper`, or `ctranslate2` is in
`sys.modules`.

## Failure modes

| Failure | Result |
|---|---|
| Helper binary or module missing from the image | Start fails with `ModelLoadError` naming the module; caught by the image check and the integration test |
| Helper killed by the kernel for host memory | Treated as a crash: the chunk fails, the next one starts a new helper. The crash message names signal SIGKILL |
| CUDA OOM during decode | Retry ladder, with a fresh process after each halving |
| CUDA OOM during load | `ModelLoadError`, failover applies |
| Helper hangs in a decode | Cancel and the processing hard timeout end the run through the shared cancel check, which the consumer runs every 2 seconds; the parent kills the helper. Each request is also capped at the hard timeout |
| Idle unload during an in-flight probe or decode | Cannot happen: `_idle_local_probe` refuses while a decode runs, and the unload drains running requests anyway |
| Two web workers and one leader change | The old leader's helper exits on EOF; the new leader starts its own |
| Stdout noise from a library | Goes to stderr; logged at WARNING |
| Interrupted Parakeet update | Parent state is untouched by helper restarts; `_restore_backup` and `.staging` cleanup behave as today |
| Fixed cost per unload | A helper start before the next decode; accepted |
| Helper bug in production | No runtime escape hatch (no setting, no in-process path). The remedy is rolling back the image |

## Cost

- A second Python process while a model is loaded. Idle RSS with every library
  imported was 83 MB in the CPU venv. The GPU image, arm64, and a loaded model
  are not measured, and host RAM guidance in `docs/installation.md` must say
  so rather than quote a figure.
- A helper start before the first decode after each unload: interpreter, the
  imports (0.8 s warm in the venv), and the model load. The load is the same
  6 to 7 seconds as today but no longer freezes the worker.
- A larger test surface: a protocol and a lifetime to test.
- No in-process fallback, by choice. One code path serves the GPU and CPU
  images on amd64 and arm64.

## Tests

Existing files and what happens to them:

| File | Result |
|---|---|
| `test_whisper_idle_unload.py` | Keeps its patch targets (`local.settings`, `_local_decode_activity`, `_GPU_ADMISSION_LIMITER`, `_last_local_decode_at`, singleton `is_loaded` and `unload_model`) because the facade names stay |
| `test_transcriber_oom.py` | Keeps `local.WhisperModelSingleton` fakes for the retry ladder. The `local.ctranslate...` reference moves to the availability check |
| `test_transcriber_cancel.py` | Keeps fakes at `get_batched_pipeline`. Add the Parakeet window-level cancel case |
| `test_transcriber_batch_size.py`, `test_transcriber_novad_clips.py`, `test_hole_retranscribe.py`, `test_transcriber_failover.py`, `test_tail_retranscribe.py` | Unchanged |
| `test_local_transcription_recovery.py` | `local.WhisperModelSingleton` patches stay. The `WhisperModel` and `local.ctranslate...` patches move: the probe is tested against a fake client |
| `test_transcriber_optional_local.py` | Rewritten around the `find_spec` check; `_LOCAL_IMPORT_ERROR`, `local.WhisperModel`, and `local.ctranslate2` no longer exist in `local` |
| `test_device_reload_and_auto_fallback.py` | The load, fallback, and `ctranslate2.get_cuda_device_count` tests move to `WhisperBackend.load` tests with injected fakes. The parent half (a `loaded.fallback` calls `note_auto_cuda_failure`, a device change restarts the helper, `mark_for_reload` restarts it) is new |
| `test_whisper_cpu_threads.py` | Constructor-kwarg tests move to `WhisperBackend.load`. New: the `load` request includes `cpu_threads` only on CPU, and a thread change changes `_load_config` |
| `test_parakeet_transcriber.py` | Pure-function, download, and re-check tests stay. Tests that patched `ParakeetModelSingleton.get_instance` or `onnx_asr.load_model` move to `ParakeetBackend.load` and `decode_windows(model, ...)`. Tests that patch `parakeet_transcriber.decode` for routing stay |
| `test_whisper_device_resolution.py`, `test_gpu_memory.py`, `test_dockerfile_onnxruntime.py` | Unchanged; check the device-resolution file for a `ctranslate2` mention at build time |
| `tests/model_guard.py` | Keeps its boundaries (they still guard the helper backends when tested in process). Add the client's `spawn` as a boundary so only the integration test can start a real helper |

New tests:

- Protocol round trip with a fake backend: `load`, a decode that yields
  segments, a Parakeet `result`, every error kind, an unknown op, and a second
  `load`.
- Segment fidelity: a nested segment with floats such as `0.1 + 0.2` and
  non-ASCII text crosses the pipe equal to the input.
- Cancel: a request canceled between segments and between windows; a helper
  that ignores `cancel` is killed after the grace, and the next decode starts a
  new one.
- Kill on idle: `unload_whisper_if_idle` ends the process (`poll()` not None),
  and a decode afterward spawns a new helper.
- Crash recovery: the child exits mid-decode, the request raises
  `HelperCrashedError`, and the next call recovers. A child that exits during
  `load` gives `ModelLoadError`.
- Stdout pollution: a fake backend that calls `print` and writes to fd 1 from
  C-level (`os.write(1, ...)`) does not break framing, and the text appears in
  the app log.
- Parent death: closing the child's stdin ends it.
- Environment: `LD_LIBRARY_PATH`, `HF_HOME`, and the `transcriber/__init__.py`
  defaults reach the child.
- No database: the helper starts and decodes with `database` and `sqlite3`
  imports blocked.
- Clean-interpreter import test for the parent (above).
- Concurrency: two decode requests in flight on one fake model return their
  own segments by ID.
- A real-subprocess integration test that needs no GPU and no model: it
  starts the child with `python -c` (or a small script under `tests/`) that
  imports `main` from `transcribe_helper.__main__` and passes a fake backend
  defined in the tests. The shipped helper has no test-only flag and no
  dynamic import of a caller-named module. It checks start, load, decode,
  cancel, exit, and process reaping.
- Image check: `scripts/check_image_runtime.py` runs `python -m
  transcribe_helper --check` as UID 1000 on both images (amd64 and arm64 CPU
  legs). `--check` imports both backends' libraries, prints their versions, and
  exits 0.

## Acceptance criteria

1. On the GPU host, a cold Parakeet load and a cold Whisper load each produce
   no `thread scheduling stalled` watchdog line from any web worker or the
   leader. Check by `grep` on the container log across the load, with
   2.104.15 as the baseline that does log it.
2. A fixed sample (a few minutes of speech) transcribed on 2.104.16 and on
   2.104.15 gives identical segments and word timestamps for each local
   backend. Run 2.104.15 twice first to measure run-to-run noise; if there is
   none, the comparison is exact equality of the JSON, otherwise state the
   noise floor and compare inside it.
3. After the idle unload, `nvidia-smi` shows GPU memory back at the baseline
   taken before the first load (same card, no other process), and the helper
   pid is gone.
4. Cancel latency: from the cancel request to the pipeline's cancelled state,
   measured for a Whisper and a Parakeet decode on the GPU host, is no more
   than one batch or window decode time plus the 5-second grace. Record the
   measured figures in the PR body.
5. After `docker stop`, no helper process remains in the container's process
   list and no GPU memory is held; after `kill -9` of the leader worker, the
   helper exits on its own within 5 seconds.
6. The CPU image works for both backends on amd64 and arm64: the image check
   (`--check`) passes in the CPU workflow, and one episode transcribes with
   Parakeet on CPU.
7. The helper's idle RSS and start time in the GPU and CPU images are measured
   and written into `docs/installation.md` and the PR body.
8. `pip-audit --strict` and `npm audit --audit-level=high` are clean.
9. With a transcription running and with the helper idle but loaded, the
   web workers respond to `/api/v1/health` within the Docker HEALTHCHECK timeout
   throughout a helper start and model load (the user-visible form of item 1).

## Docs and CHANGELOG

- `docs/transcription.md`, the paragraph at line 37: replace "A model load
  pauses the worker doing the load for a few seconds." with a statement that a
  load runs in a separate helper process, no longer pauses the web server, and
  that the next transcription after an unload waits for the helper to start
  and load. Say the helper exits on unload and GPU memory is released then.
  The "Runs where" column still reads "In the container" and stays true.
- `docs/installation.md`, Memory Requirements (lines 28 to 48) and Parakeet
  sizing: note the helper process and give its measured idle RSS from
  acceptance item 7; state that figures not measured are not given.
- `docs/glossary.md`: the Parakeet entry (line 254) says "runs in-process";
  change it. Add **Transcription helper**: the separate process that holds
  the local transcription model and exits on idle unload, linking to
  `transcription.md`.
- `docs/specs/2026-10-11-parakeet-backend-design.md`: add one line under its
  historical-design note that the in-process loading described there was
  replaced by the helper in 2.104.16, with a link to this spec. Leave the rest
  as written.
- `docs/specs/README.md`: index entry for this spec (added with this spec).
- `CHANGELOG.md`, in a new `## [2.104.16]` section, user-facing, run through
  /humanizer, with no instance identifiers and no dashes used as asides: a Fixed
  entry (loading the local model no longer freezes the web server for several
  seconds) and a Changed entry (the local model runs in a helper process that
  exits when unloaded, which frees GPU memory at that point; the next
  transcription after an unload waits for the helper to start). Do not touch
  the 2.104.15 section.
- `version.py` to 2.104.16, and run `scripts/bump_ytdlp.sh` before the image
  build.
- No change to `openapi.yaml`, `docs/api-and-webhooks.md`, the environment
  variable list, or `docs/demo-changelog.md`. Neither Dockerfile needs a change
  if `COPY src/` already includes the new package; confirm in the build and the
  CPU mirror checklist.

## Left to the builder

- Measuring everything listed as not measured, and putting the numbers in the
  PR body and `docs/installation.md`.
- A test that a faster-whisper first-run download inside the helper survives
  the idle timer.

## Changes made while building

- Constants: start deadline 60 seconds (the `ping` only), cancel grace 5
  seconds, terminate waits 5 seconds each, frame cap 64 MB, 20 stderr lines
  kept. `HelperCrashedError` and `HelperRestartedError` live in
  `utils/errors.py` alongside `ModelLoadError`. The flag is `--check`. The helper
  starts after the Parakeet file check, not in parallel with it.
- Hard timeout: the client enforces a whole-request cap, and the run deadline
  goes through the shared cancel check, so both reach the consumer's 2-second
  wake-up. The run itself is stopped at the hard timeout, and a stuck run is
  released 120 seconds later; see
  [Processing timeouts](../transcription.md#processing-timeouts).
- Process registry: children are tagged with their run, and one exit ladder
  (SIGTERM, wait, SIGKILL) serves cancel, hard timeout, and shutdown. The helper
  has its own shutdown watchdog that exits after 7 seconds (5-second decode
  join plus 2-second close allowance), inside the parent's 10-second
  SIGTERM-then-SIGKILL escalation.
- The Parakeet CPU retry after a failed auto CUDA load is driven by the
  parent.
