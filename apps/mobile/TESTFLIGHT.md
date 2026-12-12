# TestFlight: internal testing

Testers are invited as App Store Connect users with a limited role and put in an internal
TestFlight group. Internal builds need no Beta App Review: a build is installable as soon as Apple
has processed it. (No external group, no public link.)

The app is built and uploaded from this Mac with Xcode (`scripts/testflight.sh`), not Expo's build
service: `ios/` is already set up and nothing else needs an account.

| Setting | Value |
|---|---|
| Bundle id | `com.pradeepsanbuilds.mechanic` (`ios.bundleIdentifier` in `app.json`) |
| Version | `1.0.0` (`version` in `app.json`); raise it for a new round of testing |
| Build number | the time of the build (`yymmddHHMM`), so each upload is higher than the last |
| Signing | automatic, paid team; Xcode makes the distribution certificate and profile |
| Capabilities | Sign in with Apple (entitlement made from `usesAppleSignIn`) |
| Export compliance | answered in the app: `ITSAppUsesNonExemptEncryption = false` (HTTPS only), so no question per build |
| Server | the live one, `extra.apiUrl` in `app.json` (the script clears `EXPO_PUBLIC_API_URL`) |

## 1. Before the first build

1. **Xcode signed in to the paid team.** Xcode > Settings > Accounts > your Apple ID: the team list
   must show one that is not "(Personal Team)" (`L7KAV7H649` is the free team). If it doesn't,
   remove and re-add the Apple ID there.
   Or instead: an App Store Connect API key (Users and Access > Integrations > Team Keys > +,
   access **Admin**), download the `.p8` once into `~/private_keys/`, note the Key ID and Issuer ID.
2. **Team ID.** developer.apple.com > Account > Membership details (10 characters).
3. **Live server ready for Apple sign-in.** The TestFlight app talks to the live server, which
   needs the sign-in code (`rag/src/mechanic_rag/auth.py`, not deployed yet) and its parameters:
   ```bash
   aws ssm put-parameter --name /mechanic/session-secret --type SecureString --value "$(openssl rand -hex 32)"
   ```
   ```bash
   cd rag && .venv/bin/python -m mechanic_rag.auth allow <your Apple ID email>
   ```
   then `cdk deploy MechanicApp` (see `infra/stacks/app.py`).

## 2. App record (App Store Connect)

appstoreconnect.apple.com > Apps > **+** > New App: platform **iOS**, name **Mechanic Assistant**
(unique across the App Store; add a word if taken), primary language English (Australia),
Bundle ID **com.pradeepsanbuilds.mechanic** (in the list once the first build has registered it,
or register it at developer.apple.com > Identifiers with Sign in with Apple ticked), SKU
`mechanic-assistant`, User Access **Full Access**.

## 3. Build and upload

```bash
cd apps/mobile && TEAM_ID=<team id> ./scripts/testflight.sh
```

With an API key add `ASC_KEY_PATH=~/private_keys/AuthKey_<id>.p8 ASC_KEY_ID=<id> ASC_ISSUER_ID=<issuer>`
in front. The build appears under the app's **TestFlight** tab as "Processing", then "Ready to
Submit" / "Ready to Test" (5 to 30 minutes; Apple emails when done).

## 4. Internal testing group

App > TestFlight > Internal Testing (left column) > **+**:

- Name `Subject matter experts`.
- Leave **Enable automatic distribution** on, so every new build reaches the group without adding it by hand.
- Create. Under Builds, check the current build is listed (add it with **+** if not).
- Test Details on the build (What to Test), from the draft below.

## 5. Inviting a subject matter expert

Two invitations per person: first to the App Store Connect team, then to the TestFlight group.
Each step can only be done once the one before it is done.

**a. Invite them as a user** (Account Holder or Admin): Users and Access > People > **+**

- First name, last name, email (the address the invitation goes to).
- Role: **Marketing** only. Marketing is the most limited role that can be an internal tester.
  It can't upload builds, manage certificates, sign agreements, see finances or change other users.
- **Apps: untick "All Apps"** and choose only **Mechanic Assistant**.
- Leave **Access to Reports** (and any other extra permissions) unticked.
- Invite. Apple emails them "You've been invited to join … in App Store Connect"; they accept it
  and sign in with (or create) an Apple ID. The invitation expires after a while, so send it when
  they're ready. Until they accept, they're listed as "Invited" and **can't be added to the group**.

**b. Add them to the group:** App > TestFlight > Internal Testing > `Subject matter experts` >
Testers **+** > tick their name > Add. They get a TestFlight email.

**c. On their iPhone:** install **TestFlight** from the App Store, open the TestFlight email on the
phone and tap **View in TestFlight** (or enter the redeem code), then **Install**. Updates arrive in
TestFlight automatically.

**d. Let them into the app:** the app itself only lets in approved Apple IDs. Approve the email they
will use for Sign in with Apple:

```bash
cd rag && .venv/bin/python -m mechanic_rag.auth allow <their email>
```

If they pick "Hide My Email" or use a different Apple ID, they see "not approved yet"; find them
with `python -m mechanic_rag.auth requests` and `allow` the address it shows. Takes effect within a minute.

**Removing someone:** remove them from the group (TestFlight), from Users and Access, and
`python -m mechanic_rag.auth remove <email>`.

Limits: 100 internal testers per app; each can install on up to 30 devices. TestFlight builds
expire after 90 days, so upload a new build before then.

## Draft: What to Test

> - Pick a vehicle you know well and ask the questions you'd normally look up: torque figures,
>   fluid capacities, procedures, fault codes.
> - Check the cited manual pages: is the answer right and does it match the page?
> - Use the thumbs up / down on answers; a thumbs down with a few words is the most useful feedback.
> - Try voice input and the manual reader.
> - Screenshot anything odd: in TestFlight, a screenshot gives the option to send it with a comment.

## If something fails

- **"No Account for Team" / "No signing certificate":** Xcode isn't signed in to the paid team
  (step 1.1), or `TEAM_ID` is the free team's.
- **"The bundle identifier is not available":** the free team registered it first. Delete it under
  the free team at developer.apple.com > Identifiers if listed, or use a new bundle id in `app.json`
  and add it to `DEFAULT_AUDIENCES` in `rag/src/mechanic_rag/auth.py` (Apple sign-in checks it).
- **Upload rejected for the build number:** a build with that number exists; run again (new time).
- **Build stuck on "Missing Compliance":** shouldn't happen (answered in the app); answer "None of
  the algorithms mentioned above" on the build if it does.
- **Apple sign-in says "not approved" for you:** `python -m mechanic_rag.auth allow` with the
  email `requests` shows.
