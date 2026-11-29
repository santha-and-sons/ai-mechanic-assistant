# Mechanic Assistant: phone app

The web app on a phone: Expo (React Native, TypeScript), one code base for iOS now and Android
later. It talks to the same API as the web app (`rag/src/mechanic_rag/app/handler.py`).

| Tab | What it does |
|---|---|
| Ask | "What vehicle are you working on?" first (recent vehicles, search, add from LEMON), then the chat: the assistant's work streams in (searches, pages found, its notes, the answer as it is written), with follow-up questions, answer choices when it asks you something, cited sources and voice input |
| Vehicles | Vehicles in the app; **+ Add** opens the LEMON catalogue (pick vehicles, they are indexed in the background) |
| Manual | Browse or search the chosen vehicle's manual |
| Upload | PDF manuals only (the vehicle is read from them); several PDFs can be the sections of one manual |
| More | App password and server, what the index holds |

Manual pages open in the web app's own reader (`index.html` in embedded mode, set by
`window.__READER__`), so the highlighted passage and the scroll through neighbouring pages are the
same in both apps.

## Run it

Needs Xcode (iOS) or Android Studio, Node 20+. The app is on Expo SDK 54 (React Native 0.81), the
same as the other apps on this Mac, because SDK 56 and later need Xcode 26.4+; moving up is
`npx expo install expo@^<sdk>` then `npx expo install --fix` once Xcode is updated.

```bash
cd apps/mobile
npm install
npx expo run:ios        # builds the native app into the iOS simulator and starts the bundler
```

`expo run:ios` builds a development app with the native modules this app uses (speech recognition,
web view, secure storage); Expo Go cannot run it. `ios/` and `android/` are generated from
`app.json` and are not committed.

Sign in under **More**: the app password (the web app's) and, if needed, another server (default:
`extra.apiUrl` in `app.json`; a local dev server such as `http://localhost:8011` works in the
simulator).

## Ship it

Builds and store submission run on Expo's build service (an Expo account and, for iOS, an Apple
Developer account):

```bash
npx eas-cli@latest build --platform ios --profile production   # signed .ipa
npx eas-cli@latest submit --platform ios                        # to App Store Connect / TestFlight
npx eas-cli@latest build --platform ios --profile preview       # ad-hoc build for registered devices
```

Change `ios.bundleIdentifier` / `android.package` in `app.json` (`com.mechanicassistant.app`) to
your own before the first store build. Android: `npx expo run:android`, and
`--platform android` for the build commands.

## Checks

```bash
npx tsc --noEmit
npx expo lint
```
