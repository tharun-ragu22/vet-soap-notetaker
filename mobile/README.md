# Vet Soap Notetaker Mobile

A cross-platform (iOS + Android) companion app for the Vet Soap Notetaker ecosystem: a portable
exam-room microphone, recorder, note reviewer, and remote AVImark injection trigger. It
talks to the same backend (`backend/`) the Windows tray app uses.

## Framework decision brief

**Chosen: Expo (React Native) + TypeScript, tested with Jest.**

The brief called for a single shared iOS/Android codebase, fast TDD, and robust native
audio recording — and, specifically, the ability to test on a **physical iPhone 13 Pro Max**.
That last constraint is decisive.

| Criterion | Expo / React Native | Flutter | Kotlin Multiplatform |
|---|---|---|---|
| Single shared iOS+Android codebase | ✅ | ✅ | ⚠️ shared logic; UI still per-platform (Compose MP maturing) |
| Test on a physical iPhone **without a Mac/Xcode** | ✅ Expo Go / dev client — scan a QR code, runs over Wi-Fi | ❌ needs Xcode + provisioning on macOS | ❌ needs Xcode on macOS |
| TDD loop speed | ✅ Jest in Node, sub-second, no simulator | ✅ `flutter test` fast | ⚠️ JVM tests fast; iOS tests need a Mac |
| Native audio recording | ✅ `expo-audio` (AAC/M4A, permissions) | ✅ `record` package | ⚠️ expect/actual bindings, more plumbing |
| Local `.env` config, no host env vars | ✅ built-in `.env` + `EXPO_PUBLIC_*` | ⚠️ `--dart-define` / extra pkg | ⚠️ Gradle/plist plumbing |
| Shares mental model with existing code | ✅ TypeScript, same DI-through-constructors style as the tray app | ❌ Dart | ❌ Kotlin |

Expo wins on the hard requirement (iPhone testing with no Mac in the loop here) while also
giving the fastest red→green cycle: the decision logic is plain TypeScript run under Jest in
Node — no emulator, no device — so a test file executes in well under a second.

### Architecture (mirrors the desktop app's dependency injection)

The tray app wires collaborators through `build_app()` and injects fakes in tests. We do the
same here. Each service owns its logic behind a small injectable interface; the native module
sits at the very edge and is the only untested part:

- `AudioService` owns the capture state machine (`idle → recording → processing → idle`) and
  depends only on a `Recorder` interface. Tests inject a `FakeRecorder`; the real
  `useExpoAudioRecorder` (wrapping `expo-audio`) is wired in only inside a screen. It follows
  the desktop's hard rule: a failure must **never** strand the machine — a failed start falls
  back to idle, a failed stop still resets to idle rather than getting stuck in processing.

### Screens (Expo Router)

Navigation uses **Expo Router**; route files live in `src/app/` and every other file
(components, services) stays outside it. The presentational screens in `src/components/`
take their collaborators as props so their tests stay pure (RNTL against fakes); the
route files pull the wired services from `ServicesProvider` (`src/services/context.tsx`,
the mobile analogue of the desktop `build_app()`) and pass them down.

| Route | Screen | Purpose |
|---|---|---|
| `/` (`index`) | `RecorderScreen` | One-tap capture of a whole appointment (feature A) |
| `/history` | `HistoryScreen` | **Notes**: the backend-synced appointment feed, one row per recording naming every animal, searchable by pet name (feature B) |
| `/appointment/[id]` | `AppointmentScreen` | The shared transcript and a SOAP card per animal (tap a name to collapse its card; Inject stays): edit, **Regenerate**, **Save**, **Inject into AVImark** per animal, and **Delete** (features B & C) |
| `/settings` | `SettingsScreen` | The backend URL and optional API key, saved on the device and applied live |
| `/uploads` | `UploadsScreen` | **Outbox**: recordings still on the phone: where each is up to and why, with **▶ Play** / **■ Stop** (one at a time, from its own copy, so an upload finishing doesn't cut it off; leaving the Outbox stops it), **Retry** and **Discard** |

Notes, Outbox and Settings open from the **☰ menu** at the top left of the home screen.
Outbox is only in the menu while a recording is waiting to upload or has failed, so it isn't
mistaken for Notes; the home screen's upload banner opens it too.

One recording can cover several animals: the backend's AI writes a separate SOAP note for
each, and they share the one transcript. Everything on the appointment screen is a local
draft until **Save**, which writes the whole appointment back; **Regenerate** rewrites the
notes from the (corrected) transcript as an unsaved preview, matching animals by name. While
the notes are still generating, the screen shows the transcript and polls until they land.

**Inject into AVImark** (feature C) posts an injection request for that animal's exam to the
backend; the phone never talks to the exam-room PC directly. The Windows tray app polls
the backend, then pastes the note into AVImark — or shows its Safety Flyout if AVImark
isn't foreground. See the repo `backend/README.md` "Remote AVImark injection" section.

### Uploads and retries

A recording is saved on the phone (`uploads/` in the app's documents) **before** any upload is
attempted, so nothing is lost if the backend is down or the app is killed. The queue
(`src/services/upload/uploadQueue.ts`) uploads in recording order:

- **Backend unreachable** (no answer at all — wrong address, PC off, firewall): it keeps
  retrying every 30 seconds and whenever the app returns to the foreground, for as long as
  that lasts. These never count as failures. Each try starts with a quick check that anything
  answers at the backend's address (`GET /api/health`; any reply counts, even an error, so an
  older backend without that route works too); with no answer in
  5 seconds the row shows "Can't reach the backend — retrying automatically" straight away,
  rather than after the 8-minute upload timeout (a firewall that silently drops the request
  would otherwise hang every try that long).
- **Backend error replies** (e.g. a 502 when transcription fails): after 5 the automatic
  retries stop and the recording shows as **failed** — the home banner turns red ("N recordings
  failed to upload — tap to review").
- **No speech heard** (a 422 — the backend found no intelligible speech, e.g. the microphone
  was covered or muted): failed straight away with no automatic retries, since the same audio
  would fail again and each try pays for transcription. It shows as "No speech heard in this
  recording" with Retry and Discard as usual.
- **Notes failed but the transcript was saved** (a 202 from an older backend): the audio is no
  longer needed; only the note generation is retried, never a re-upload.

Uploads are **asynchronous**: each one is sent with `Prefer: respond-async` and an
`Idempotency-Key` (the queue entry's UUID). The backend replies within seconds that it's
processing the recording, and the phone deletes its copy of the audio. The upload doesn't stay
open through transcription and note generation, so a dropped connection or a backgrounded app
can't cause a duplicate re-upload. If the phone does send the same recording again, the key
returns the existing appointment.

**Finished notes are announced in the app, not by push notification.** While the app is in the
foreground and a recording is processing, it keeps the backend's `GET /api/events` stream open
(`src/services/events/appointmentWatcher.ts`, reconnecting with 1–30 s backoff) and re-checks
each waiting appointment whenever it reconnects, so results that finished while the app was in
the background still show up. A toast ("Note for Bella succeeded") appears over any screen,
unless that appointment is already open. There are deliberately no push notifications: nothing,
not even animal names, leaves the clinic LAN, and the phone doesn't need internet access. The
trade-off is no alert while the app is in the background.

**☰ → Outbox** (or tapping the banner) lists every recording that hasn't become notes yet, with
its status, a plain-words reason and when it last tried ("Last tried 2 min ago"), a **Retry**
(which opens the notes when it lands) and a two-tap **Discard**. Discard works even while a
recording is uploading: it cancels the upload first. (If the backend had already received the
whole recording, it may still finish it, and the appointment appears in Notes.) Audio leaves
the phone only after a successful upload or a confirmed Discard — never automatically.

> **Dependency note:** the React family is pinned to `19.2.3` (a `react-dom` override
> plus an exact `react-test-renderer`) so the `expo-router` deps resolve under a plain
> `npm ci` without `legacy-peer-deps` — which would otherwise drop jest-expo's peer
> Jest preset and break the test run.

## Getting started

```bash
cd mobile
npm install
cp .env.example .env        # then edit values for your clinic backend
npm test                    # Jest — the TDD suite (runs in Node, no device needed)
npm run typecheck           # tsc --noEmit
npm start                   # Expo dev server (QR code)
```

### Running on a physical iPhone 13 Pro Max

1. Install **Expo Go** from the App Store on the phone.
2. `npm start` on your dev machine, with the phone on the **same Wi-Fi**.
3. Scan the QR code with the Camera app → it opens in Expo Go.

Microphone recording works in Expo Go. If you later add native modules Expo Go doesn't bundle,
switch to a dev client: `npx expo run:ios` (needs a Mac) or an EAS build.

## Installing on the vet's phone (standalone pilot build)

Expo Go (above) is only good for a tethered demo — it needs your dev server running and the
phone on the same Wi-Fi. For a multi-day pilot where the vet uses the app on their own, build a
**standalone app with EAS** (Expo's cloud build service — no local Xcode/Android Studio needed).

The backend address is **editable in-app** — open **Settings** from the ☰ menu and enter the
clinic backend's URL (and optional API key); it's saved on the device and applied live, no
rebuild needed. The `EXPO_PUBLIC_*` value baked in at build time (below) is only the *default*
the vet sees on first launch — you can even ship a build with none set and have the vet type it
in on first run. This pilot points the app at the clinic PC's **LAN IP** (e.g.
`http://192.168.1.50:8443`), which means **the phone must stay on the clinic Wi-Fi**; point it
at a publicly reachable URL instead (in Settings or baked in) to drop that constraint.

> The config for a plain-HTTP LAN backend is already wired up: `app.json` allows Android
> cleartext traffic (`expo-build-properties → usesCleartextTraffic`) and adds the iOS App
> Transport Security + Local Network exceptions. Without these a release build silently fails
> every request. (These are deliberately permissive for a LAN pilot; tighten before any App
> Store release.)

### One-time setup

```bash
npm install -g eas-cli          # or use: npx eas-cli@latest <command>
eas login                       # free Expo account
cd mobile
eas init                        # creates the EAS project + writes projectId into app.json
```

Optionally set the *default* backend address baked into the build. Edit `eas.json` and replace
the placeholder IP in **both** the `preview` and `production` profiles' `env` block:

```jsonc
"env": { "EXPO_PUBLIC_VETSCRIBE_API_URL": "http://<clinic-PC-LAN-IP>:8443" }
```

Find the PC's LAN IP with `ipconfig` on the clinic machine (the `IPv4 Address` on the active
adapter). **Give that PC a static IP or a DHCP reservation on the clinic router** so the address
stays put. If it does change, the vet just updates it in the app's **Settings** screen — no
rebuild — since the baked value is only the first-launch default.

If the backend requires a bearer key (`VETSCRIBE_BACKEND_API_KEY`), don't commit it to
`eas.json`. Store it as an EAS environment secret so it's injected at build time:

```bash
eas env:create --name EXPO_PUBLIC_VETSCRIBE_API_KEY --value "<the-key>" --visibility secret --environment production
```

(Leave it unset if the backend is unauthenticated.)

### Android — direct `.apk` install (easiest, free)

```bash
eas build --platform android --profile preview
```

EAS returns a download URL for an installable `.apk`. Send it to the vet; on the phone they open
the link, allow **Install unknown apps** for the browser when prompted, and install. Done — no
account, no store.

### iPhone — TestFlight (needs a paid Apple Developer account)

iOS has no sideloading, so a standalone iPhone install goes through **TestFlight**, which
requires enrolling in the **Apple Developer Program ($99/yr**, using your Apple ID — Apple
has no free standalone-install path).

```bash
eas build --platform ios --profile production     # EAS handles signing; sign in with your Apple ID when asked
eas submit --platform ios --latest                # uploads the build to App Store Connect / TestFlight
```

Then in App Store Connect → your app → **TestFlight**, add the vet as an internal or external
tester by email. They install the **TestFlight** app from the App Store and accept the invite.

### On first launch (both platforms)

- Open **Settings** from the ☰ menu and confirm (or enter) the **Backend URL** for the clinic.
  If a default was baked in it's already filled; otherwise type it once and tap **Save**. The home
  screen shows a red "No backend set" hint until one is saved.
- The app asks for **microphone** permission (recording) — allow.
- On **iOS 14+** it also prompts for **Local Network** access the first time it reaches the LAN
  backend — the vet must **allow** this, or every request fails.
- Make sure the clinic PC's firewall allows inbound TCP on the backend port (`8443`) and the
  backend is bound to `0.0.0.0` (it is by default) so the phone can reach it over the LAN.

## Shipping an update (automatic, over the air)

Once a build is on the vet's phone, **JS-only changes ship themselves**. CI's `deploy-mobile` job
(`.github/workflows/ci.yml`) publishes an `eas update` to the **`production` channel** whenever:

- the push is to `main` (never a pull request — a PR, including one from a fork, must not reach the
  Expo token), **and**
- the push changed something under `mobile/` other than markdown, **and**
- the whole test suite is green (desktop matrix, backend, mobile; the note-generation evals too when
  they run).

The vet's app downloads the new bundle in the background and applies it on the **next launch** — so
relaunch twice to see a change land.

### One-time setup: the `EXPO_TOKEN` secret

Until the secret exists the job runs and skips the publish with a note in the run summary, so nothing
goes red. To turn it on: expo.dev → **Account settings → Access tokens** → create a token (a robot
account's token is the tidier choice for CI), then add it to GitHub as the repository secret
**`EXPO_TOKEN`** (*Settings → Secrets and variables → Actions*). If the clinic backend ever needs a
bearer key, add `EXPO_PUBLIC_VETSCRIBE_API_KEY` as a secret too; the job passes it through when set.

### When CI says a new build is needed

`runtimeVersion` uses the `appVersion` policy, so an over-the-air update is offered to **every build
carrying the same `expo.version`** — including one compiled before the change. If the push touched a
file that affects the native layer (`app.json`, `eas.json`, `package.json`, `package-lock.json`,
`babel.config.js`, `assets/**`), the job deliberately **stops before publishing** and the run summary
says so: bump `expo.version` in `app.json` and run `eas build --platform all --profile production`
instead. Shipping JS that calls a native module the installed binary doesn't contain would crash the
app on launch, with no way for the vet to recover from the phone.

### Rolling an update back

```bash
cd mobile
eas update:list --branch production          # find the last good update group
eas update:rollback                          # interactive: pick what to roll back to
```

A rollback is itself an update, so the phone picks it up on the next launch like any other.

Publishing by hand (if CI is down) is the same command the job runs:

```bash
cd mobile
EXPO_PUBLIC_VETSCRIBE_API_URL=http://<clinic-PC-LAN-IP>:8443 \
  eas update --channel production --message "manual: <what changed>"
```

> The `env` block in `eas.json` applies to **builds only** — `eas update` bundles with whatever
> `EXPO_PUBLIC_*` is in the environment (or a local `.env`, which *overrides* a shell variable). That's
> why the CI job reads the URL back out of `eas.json` and exports it, and why a manual publish should
> pass it too.
>
> Note that the baked default doesn't reach the app today, in builds or updates: `src/config/env.ts`
> reads `env.EXPO_PUBLIC_VETSCRIBE_API_URL` off a `process.env` passed in as a value, and Expo's Babel
> preset only inlines *literal* `process.env.EXPO_PUBLIC_X` expressions, so the value never lands in the
> bundle. The vet types the URL into **Settings** on first launch — which is the flow described above.
> A device with a saved backend is unaffected regardless; the saved value always wins.

## Configuration (local `.env`, no host env vars)

The backend URL and API key are configurable **in-app** via the Settings screen and persisted on
the device (AsyncStorage), which overrides everything below. The `.env` / `EXPO_PUBLIC_*` values
are the build-time **defaults** used until the vet saves something — handy for dev (`expo start`)
and for pre-filling a pilot build.

Expo loads a local `.env` automatically. Only variables prefixed `EXPO_PUBLIC_` are exposed to
the app bundle. Copy `.env.example` → `.env` and fill in:

| Variable | Purpose |
|---|---|
| `EXPO_PUBLIC_VETSCRIBE_API_URL` | Base URL of the backend, e.g. `http://192.168.1.50:8443` (the backend's default port) |
| `EXPO_PUBLIC_VETSCRIBE_API_KEY` | Shared bearer secret (matches the backend's `VETSCRIBE_BACKEND_API_KEY`); leave blank if the backend is unauthenticated |

`.env` is git-ignored; `.env.example` is committed as the template.

## Testing

```bash
npm test               # run once
npm run test:watch     # TDD watch mode
```

Jest uses the `jest-expo` preset (transforms TypeScript and the Expo/RN ES modules). Pure-logic
services import no native module, so their suites run anywhere.

Three layers of test run under the same `npm test` (and so under CI's `test-mobile` job):

- **Unit** — services and components in isolation against injected fakes (`*.test.ts(x)`).
- **Integration** (`src/integration/*.integration.test.ts`) — the real `ApiClient` driven
  against `FakeBackend`, an in-memory stand-in faithful to `backend/`'s routes and JSON shapes.
  Covers cross-device sync (two clients, one backend) and the remote-injection bridge (phone
  request → desktop poll/ack, including fresh-note resolution).
- **End-to-end** (`src/integration/screens.e2e.test.tsx`) — the real screens rendered and driven
  with actual gestures (tap record, edit + save, tap Inject) through the real `ApiClient` and
  `FakeBackend` — the closest thing to a device run in Node, with mocked audio uploads.
  Includes the upload failure paths: a backend that can't be reached (keeps retrying, then a
  manual Retry from the Outbox screen lands) and one that keeps returning 502 (stops after 5,
  shows why, and Retry uploads it after recovery), plus a recording with no speech (a 422:
  failed at once, never retried in the background).

### Local dev note (this repo's WSL checkout)

`/workspace` here is a 9p/drvfs mount whose concurrent `rename` semantics break npm's installer.
`node_modules` is therefore installed on the native ext4 filesystem and symlinked in. This is a
dev-machine quirk only — CI and a normal clone just run `npm install` directly.
