# Thinair

Hand a coding task to an agent from your phone, on a server you own. Your code, your agent login
and the results stay on your machine; Thinair has no hosted service, account or tracking.

Point it at a GitHub repository, type the task, and a coding agent CLI (Claude Code, Codex, Gemini
CLI and others) works on it inside a locked-down Docker container, using **your own** agent
sign-in. You get the diff, the result of your project's tests run by Thinair (not the agent's word
for it), and a button that opens the pull request. It can also measure the smallest CPU and memory
your tests pass with.

**It is for you if** you have, or want, a small server (1-4 GB is enough) or a computer you leave
on, you already pay for or have free access to a coding agent, and you care where your code and
logins live.

**Use something else if**

- you want no setup at all: [Claude Code on the web](https://code.claude.com/docs/en/claude-code-on-the-web)
  and [Codex cloud](https://learn.chatgpt.com/docs/cloud) run on their makers' machines;
- you want to steer a session already running on your laptop: [Happy](https://happy.engineering);
- you want a native iPhone or Android app (Thinair is a web app you add to the home screen);
- your code is not on GitHub.

**What it does not promise:** the agent's model provider still receives whatever the agent reads,
under your agreement with them. Passing tests are evidence, not proof; review the change. It is a
young project with one maintainer.

## The 30-second demo

<p>
  <img src="docs/screenshots/home.png" width="240" alt="Home: a box asking what the agent should do">
  <img src="docs/screenshots/result.png" width="240" alt="A finished task with its test result">
  <img src="docs/screenshots/review.png" width="240" alt="Reviewing the change on a phone">
</p>

(Sample data.)

On your phone, open Thinair, add `https://github.com/you/your-api` as a project, choose
**Resource profile** and tap **Start profile**.
The log streams in while Thinair clones the repo, installs its dependencies once, and re-runs the
tests at 2, 1, 0.5 and 0.25 CPUs with less and less memory. A run that gets killed for lack of
memory shows up as 💥. About a dozen runs later you get a card: *Minimum that passes: 0.25 CPU /
256 MiB. Recommended: 0.5 CPU / 384 MiB.* Switch to **Agent task**, type "make the flaky date
test deterministic", and watch Claude Code work. When it finishes, review the diff.

## Status

Early. It has agent tasks with live logs, diff review and pull requests (public and
private repositories), replies and approvals from the phone, resource profiles, notifications
and several users. Built-in agents: Claude Code, Codex and Gemini CLI, plus agents from the ACP
registry.

## Try it on your own computer first

No server needed. You need [Docker Desktop](https://docs.docker.com/desktop/) running (Windows or
macOS), or Docker with the Compose plugin (Linux).

Windows, in PowerShell:

```powershell
irm https://raw.githubusercontent.com/SudeepSigdel/ThinAir/main/install.ps1 | iex
```

macOS and Linux (not tried on macOS, and neither script on a clean machine):

```sh
curl -fsSL https://raw.githubusercontent.com/SudeepSigdel/ThinAir/main/install.sh | THINAIR_PHONE=skip sh
```

To read a script before running it, save it first: `irm <that address> -OutFile install.ps1`,
open the file, then `powershell -ExecutionPolicy Bypass -File install.ps1` (for the shell script:
`curl -fsSLO <address>`, read it, `sh install.sh`).

It ends with a one-time link that opens Thinair; press **Sign in**. Add a public GitHub repository
and start a **Resource profile**: that needs no agent account. For an agent task, sign in to your
agent under **Settings, Agents**.

It works while the computer is awake and Docker is running, and only this computer can reach it.
To use your phone too, the simplest safe way is [Tailscale](https://tailscale.com/download) on
both: run `tailscale serve --bg --https=443 http://127.0.0.1:8080`, add
`THINAIR_PUBLIC_URL=https://<your-computer>.<tailnet>.ts.net` to `~/thinair/.env`, run
`docker compose up -d` there, then `docker compose exec thinair thinair qr` (these phone steps are
not yet tried on Windows). On a network you trust you can instead set `THINAIR_BIND=0.0.0.0`, but
that is unencrypted and the app can't be installed on the phone.

## On a server (always on)

You need a Linux machine (a 1–4 GB VM is enough, ARM or x86). On a fresh one the installer offers
to install Docker for you. Creating a new server? [deploy/cloud-init.yaml](deploy/cloud-init.yaml)
does the whole setup at first boot (not yet tried on a real server). Using Oracle Cloud's free Arm machines?
See [docs/oracle.md](docs/oracle.md). Then run:

```sh
curl -fsSL https://raw.githubusercontent.com/SudeepSigdel/ThinAir/main/install.sh | sh
```

The installer puts everything in `~/thinair`, creates your login token, starts Thinair from
ready-made images (nothing is built on your machine) and sets up HTTPS for your phone without
asking: on a machine with a public IP address, Thinair gets an address like
`https://203-0-113-7.sslip.io` with a free Let's Encrypt certificate (no domain or account
needed). It ends with **a QR code: scan it with your phone's camera** and you are signed in. The
code works once, for 30 minutes. Sandbox images are prepared in the background meanwhile, and
`thinair doctor` checks the setup (you only see its report if something needs fixing).

Run the same command again later to upgrade; your settings are kept (`thinair doctor` says when a
new version is out). You can read the script first:
`curl -fsSL .../install.sh -o install.sh && less install.sh && sh install.sh`.

Lost the token? It is `THINAIR_ADMIN_TOKEN` in `~/thinair/.env`, or create another with
`cd ~/thinair && docker compose exec thinair thinair token create --name phone`.

The first job builds the small sandbox images (Python, Node, git). Later jobs reuse them.

<details>
<summary>Without the installer (from the source)</summary>

```sh
git clone https://github.com/SudeepSigdel/ThinAir.git
cd ThinAir
cp .env.example .env              # optional: every setting has a sensible default
docker compose pull               # ready-made images; or `docker compose build` to build them
docker compose up -d
docker compose logs thinair | grep -A3 "admin token"
```

Copy the token from the log (it is shown only once). To pin a version, set `THINAIR_VERSION`
(for example `0.2.0`, or `edge` for the latest commit) in `.env`.
</details>

### Using it from your phone

Thinair itself listens only on `127.0.0.1`; phones reach it through HTTPS (installing the app
needs it). The installer picks the way by looking at the machine, in this order:

1. **Tailscale is already set up here with HTTPS certificates:** it uses `tailscale serve`
   (private to your tailnet).
2. **The machine has a public IPv4 address:** Caddy serves `https://<ip-with-dashes>.sslip.io`
   ([sslip.io](https://sslip.io) turns that name into your IP) with a Let's Encrypt certificate.
   Ports 80 and 443 must be reachable from the internet. On cloud servers that usually means one
   rule in the provider's firewall (Oracle: the VCN security list, AWS: the security group,
   Google Cloud: a VPC firewall rule, Azure: the network security group); the installer tells
   you which while it waits for the certificate.
3. **Otherwise** (a home machine behind a router, carrier NAT) it asks once: **Tailscale Funnel**
   (a public `https://<machine>.<tailnet>.ts.net` link, nothing to install on the phone),
   **Tailscale** (private, the phone needs the Tailscale app), your own domain, or skip.

To choose yourself, run the installer again with `THINAIR_PHONE=` one of `auto`, `public`,
`tailscale`, `funnel`, `domain` (with `THINAIR_DOMAIN=thinair.example.com`) or `skip`:

```sh
curl -fsSL https://raw.githubusercontent.com/SudeepSigdel/ThinAir/main/install.sh | THINAIR_PHONE=tailscale sh
```

Upgrading never changes how an existing install is reached: Tailscale and your own domain keep
working as they are. `THINAIR_PUBLIC_IP=<address>` skips the IP lookup (one anonymous request to
`https://ipv4.icanhazip.com`), for example when outgoing traffic leaves through another address.

**The sslip.io address follows the IP.** If your provider gives the machine a new public IP (some
do on stop/start), the old address stops working: `thinair doctor` and the server's log say so.
Run the installer again; it moves Thinair to the new address and shows a new QR code, which your
phone scans once. Reserve a static IP with your provider to avoid this.

**Public by default.** With the sslip.io address (or your own domain), Thinair's login page is on
the internet. Signing in needs a one-time pairing code or a 256-bit token, wrong attempts are
rate-limited per address, and the API docs are only shown after logging in. To keep it private,
use `THINAIR_PHONE=tailscale`, or allow only your own IP to ports 80 and 443 in the provider's
firewall.

By hand: a [Cloudflare named tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)
to `http://localhost:8080` works too (not Cloudflare's quick tunnels: they don't support the
live log stream). Or point your own domain at the server, set `THINAIR_DOMAIN=thinair.example.com`
in `.env`, open ports 80 and 443, and run `docker compose --profile https up -d`.

Then sign your phone in by scanning a QR code: run `thinair qr` (with Compose:
`cd ~/thinair && docker compose exec thinair thinair qr`) and point the phone's camera at it. The
installer shows one at the end when phone access is set up. The code works once, for 10 minutes,
and never contains your token: the phone gets a token of its own, which you can revoke on its own
(`thinair token list`, `thinair token revoke <id>`). Or open the URL and paste your token.

No camera? `thinair qr --short` also prints a short code like `K7QM-2XVD`: open the address and
type it into "Or use a code" on the login screen. It is the same one-time pairing, valid for the
same time; 20 wrong guesses (from anywhere) burn the short code, and the QR code keeps working.

### Around the app

Three tabs at the bottom: **Projects**, **Activity** (every job, newest first) and **Settings**
(GitHub, Agents, Notifications, Setup health, **Devices**, **People**, the version and address,
Log out). **Devices** lists the phones signed in as you with a **Revoke** for each, and **Add a
phone** draws a pairing QR code (and the typed code) right in the app. **People** (admins) adds
someone and shows the code for their phone.

On a job, the agent's words read as prose, its tool calls are one line you tap to expand, and
the raw log is folded away. New messages only scroll the page when you're already at the bottom;
otherwise a "New messages" pill appears. An approval is a card with the exact command, a
countdown to when the agent gives up waiting, and the agent's own buttons.

**Review changes** opens the diff built for a phone: lines wrap (with a switch for sideways
scrolling), each file folds, big and binary files start closed, and two buttons jump between
changes across files. **Create pull request** sits in the bar at the bottom (or **Connect GitHub**
when it isn't connected); the first pull request you open gets a small celebration, and only the
first. It respects reduced-motion settings, works in dark mode and down to 320 px wide.

### The guided first run

The first time you open the app it shows **You're connected** and walks four steps, each with
**Skip for now**: connect GitHub, sign in to your agent (pick Claude Code, Codex or something
else first, and Thinair starts preparing that agent in the background), pick a repository, and try
a first task. A **Finish setting up** card on Projects remembers where you were, and
**Dismiss** hides it for good. Admins also get **Setup health** (at the bottom of Projects): the
same checks as `thinair doctor`, problems first, with one-tap fixes such as **Prepare now** for
the sandbox images. Opening it sends nothing anywhere.

`thinair stats` prints when each step happened and how long it took (paired, GitHub connected,
agent signed in, first job, first agent success, first pull request). **Those timestamps never
leave your server**: Thinair has no telemetry and nowhere to send any. If you want to share them,
paste the command's output into an issue yourself.

Then use "Add to Home Screen". It runs like an app. Jobs keep
running on the server when you close it, and the live log picks up where it left off when you
come back.

## Projects

The home screen lists your **projects** (GitHub repositories), most recently used first, with
each one's latest job and how many are still running. Add one by pasting its URL. A project's
page is where you start jobs on it and see its history; every job page links back to its
project, so moving between repositories is two taps.

Each job still works on its own fresh copy of the repository, so jobs never see each other's
changes and several projects can run at the same time. What carries over:

- **Defaults.** Admins can set a project's default agent and branch (**Project defaults** on its
  page, or `PATCH /api/repos/{id}`). New jobs that don't pick one use them.
- **Dependency cache.** Package downloads (pip, uv, npm, yarn) are kept per project and user, so
  the next job on that project installs without downloading again. Only the install step sees
  the cache; each user has their own, so nobody's jobs read files another user's jobs wrote.
  `thinair cache list` shows them, `thinair cache clear` frees the space, and
  `THINAIR_DEPENDENCY_CACHE=false` turns it off. Remote runners don't use it.

## Running a coding agent

Each agent logs in **once, with your account**, into its own Docker volume on your server.

**From your phone (Claude Code, Codex):** open **Agents** in the app and tap **Sign in**. Open the
sign-in page it links to, sign in with your own account, then paste the code back (Claude Code)
or enter the code shown in the app at OpenAI's page (Codex; turn on device code login in your
ChatGPT security settings first). Thinair runs the agent's own login inside the agent's container
and only passes the link and the code along; the login itself stays in the agent's volume
([docs/agents.md](docs/agents.md#in-app-login-sign-in-from-the-phone)).

**From a terminal** (every agent, including Gemini CLI):

```sh
uv run thinair auth claude        # from a checkout with Python + uv (needs a terminal)
# or, with Docker Compose:
docker compose exec thinair thinair auth claude --print-command   # then run the printed command
```

In Claude Code, type `/login`, open the link on any device, sign in, paste the code back, then
type `/exit`. Check the result with `thinair auth claude --check`. As an alternative, generate a
token on your own computer with `claude setup-token` and set `CLAUDE_CODE_OAUTH_TOKEN` in `.env`.

Then open a project in the app, describe the task, pick the agent, and start it. You get
the agent's messages live, its summary, and the full diff. Nothing is pushed anywhere unless
you tap **Create pull request** (see below).

The same works for **Codex** (`thinair auth codex`: it shows a link and a one-time code, or set
`CODEX_API_KEY`) and **Gemini CLI** (`thinair auth gemini`, choose "Sign in with Google", or set
`GEMINI_API_KEY`). Google notes that for unpaid-tier and Google One accounts Gemini CLI was
replaced by Antigravity CLI; an API key still works.

Agents that speak the [Agent Client Protocol](https://agentclientprotocol.com) (ACP) work too:
**Claude Code (chat)** and **Gemini CLI (chat)** are built in and reuse the `claude` / `gemini`
logins.

### Models, replies and usage

With Claude Code you pick the **model** (Opus, Sonnet, Haiku) and **effort** for each task, or leave
both on the default. When a task finishes, type in the **Reply** box to keep going: Thinair makes a
fresh copy of the same commit, puts the earlier change back and resumes the agent's own session, so
it remembers what you discussed. The diff is the whole change so far, and a pull request from a
reply updates the one the first task opened. (Agents that can't resume a session get a short note of
what happened before. Dependencies are installed from the original commit, so a package the earlier
change added is not preinstalled.)

When the agent changed something, Thinair runs the project's tests itself and shows the outcome
with the result: passed, failed, no tests found, could not run, or timed out. If they fail it also
says whether they failed before the change, and it points out when the agent edited the tests or
the installed packages. The tests run in the copy the agent worked in, so a pass is good evidence,
not proof.
Turn it off with `THINAIR_VERIFY_TESTS=false`.

**Clean copy.** Those tests run where the agent worked, so it could have changed installed
packages or the test runner. Noticing that is only a hint: Thinair looks at which files changed
since the install, and skips caches such as `__pycache__`, so deletions, links and cached code can
slip past. For stronger evidence, use a clean copy. **Check in a clean copy** tests again from a fresh clone of the
starting commit: dependencies installed from that commit, then only the change in the diff, with
that commit's test command. Thinair does this by itself when the agent changed tests, test
settings or installed packages (`THINAIR_AUTO_CLEAN_CHECK=false` turns that off). It adds roughly
15-30 seconds on a small project. If the change edits dependency files, the clean copy says it used
the old ones and offers a second run with the new ones, which runs install scripts the agent chose.
It rules out what the diff does not show. It is not proof: a change can still alter the tests or
how they are configured, so review it.

The agent also writes the commit message and pull request text for its change, in your
repository's style, and you can edit them before anything is pushed. **Settings > Usage** adds up
runs, tokens and estimated cost by model and by project.

Each result shows what the run used: tokens, the models involved and the CLI's own cost estimate
(not a bill; on a subscription it is what the same work would cost on the API).

Agents run in a fuller image with `git`, `curl`, `make` and a compiler (about 1.6 GB of disk per
stack, downloaded once). On a small disk set `THINAIR_AGENT_TOOLS=slim`.

### Conversations: reply and approve from your phone

With an ACP agent (for example **Claude Code (chat)**), tick **Keep the conversation open** when
you start a task. When the agent finishes a step it waits for you: reply with more instructions,
tap **Stop this step** to interrupt it, or **Finish** to collect the result and diff as usual.
Tick **Ask me before it acts** as well and every command or file edit the agent wants to make
shows up as a card with the agent's own choices (allow once, always allow, reject). Nothing
happens until you answer; an unanswered request is refused after `THINAIR_AGENT_IDLE_S`
(10 minutes), and so is the whole conversation if you don't reply. While it waits the sandbox
keeps running and holds one job slot (`THINAIR_MAX_CONCURRENT_JOBS`). Only the person who
started the job can answer it. Agents that run one task at a time (the plain `claude`, `codex`,
`gemini` configs) keep working as before.

### More agents, from the ACP registry

The official [ACP registry](https://github.com/agentclientprotocol/registry) lists about 45
coding agents (GitHub Copilot, Cursor, OpenCode, Goose, Kiro, Qwen Code, Cline, Amp, Codex
through ACP, and more), each pinned to a version. Thinair can add any of them that runs on
Linux (43 of 45 today):

```sh
thinair agent search              # what's there, and whether Thinair can install it
thinair agent add opencode        # writes data/agents/opencode.yaml (pinned version)
thinair auth opencode             # log in with the agent's own login, in its own volume
thinair agent remove opencode
```

(With Compose: `docker compose exec thinair thinair agent add opencode`.) npm agents are
installed with `npm install -g <package@version>`; others are downloaded from the vendor's
release, checked against the registry's sha256 when it has one, and unpacked in a separate build
stage. Each agent keeps its login in `thinair-auth-<id>` (per user), like the built-in ones. The
registry doesn't describe how each agent logs in, so `thinair auth <id>` starts the agent's own
CLI; see [docs/agents.md](docs/agents.md) for which ones were checked and what to expect.

Adding another agent takes one YAML file, no code changes. See [docs/agents.md](docs/agents.md).

## Private repositories

**Connect GitHub** (header link in the app, once, as an admin): Thinair creates its own private
GitHub App on your account, you choose which repositories it may see, and you are done. No token to
copy, no `.env`, no restart. Adding a project then becomes tapping a row in your repository list.
Each job gets a key for **one repository**, valid at most an hour and revoked when the step ends;
pull requests are authored by the app's bot, so you can approve and merge them under branch
protection, and your CI runs. Details, security notes and troubleshooting: [docs/github.md](docs/github.md).
Needs `THINAIR_PUBLIC_URL` (the installer sets it). The app's private key is stored on the server
in `secrets/github-app.json` (mode 0600), never in the database or environment.

### Advanced: a token in `.env`

Still supported, and used for repositories the app can't see. Create a [fine-grained GitHub token](https://github.com/settings/personal-access-tokens/new):
choose **Only select repositories**, pick the repos, and give it **Contents: Read-only** (nothing
else; add write access only if you want pull requests, see below). Put it in `.env`, then restart (`docker compose up -d`):

```sh
THINAIR_GITHUB_TOKEN=github_pat_...
```

Or keep it in a file (Docker secrets, chmod 600) and set `THINAIR_GITHUB_TOKEN_FILE` to its path.

The token is used **only by the short-lived clone container**. Git reads it from that
container's environment, so it never appears in a command line, in the cloned `.git/config` or in
the workspace, and it is masked in every log. Install, test and agent containers never get it, so
code in the repo and the agent can't read it. It is never stored in Thinair's database. Public
repos keep working with the same token. When the token expires, clones fail with a message
saying so: create a new one and restart.

### Several people, each with their own GitHub

With several users, the server's GitHub connection is for admins (or everyone, with
`THINAIR_GITHUB_FOR_MEMBERS=true`). A member can instead connect **their own** GitHub account:
Settings > GitHub > **Connect my GitHub**. GitHub asks them to allow Thinair, they choose their
repositories, and their tasks then clone and open pull requests with **their** installation. Their
installation is theirs alone: other members, and the server's own, can't use it, and they can't use
the server's unless allowed.

For the admin, once: the app has to be public so other accounts can install it (GitHub >
the app's settings > Advanced > **Make public**; the Connect GitHub screen links there). An app
created before this feature needs one **Disconnect, then Connect** to enable it. See
[docs/github.md](docs/github.md) for how ownership and verification work.

### Opening a pull request

When an agent task succeeds with changes, its page offers **Create pull request** (and
**Download patch**, to `git apply` it yourself). Thinair then:

1. fetches the exact commit the agent worked on (in a clone container),
2. applies the agent's change byte for byte and commits it,
3. pushes the branch `thinair/<job-id>` (only Thinair writes to these branches), and
4. opens the pull request against the branch you ran the task on (or the default branch).

With the app, nothing to set up. With a token it needs **Contents: Read and write** and
**Pull requests: Read and write** on the repository. Commits are authored as `THINAIR_GIT_AUTHOR_NAME` /
`THINAIR_GIT_AUTHOR_EMAIL` (use your GitHub noreply address to have them linked to your
account). Pushing still never happens inside the agent's sandbox: the agent never sees the
token. Changes larger than 5 MB can't be turned into a PR from Thinair.

## Several users

By default you are the only user: the owner, called `admin`, who logs in with
`THINAIR_ADMIN_TOKEN`. To let someone else use your server:

```sh
docker compose exec thinair thinair user add alice           # prints alice's first token
docker compose exec thinair thinair user add bob --admin     # an admin sees and manages everything
docker compose exec thinair thinair auth claude --user alice --print-command
```

- **Members see only their own jobs** (and only repositories they have run jobs on). Someone
  else's job is simply "not found". Admins see all jobs. Retrying a job or opening a PR from it
  keeps its original owner.
- **Agent logins are per user.** Alice logs in to Claude Code with her own account, in her own
  volume `thinair-auth-claude.alice`, so nobody runs on someone else's subscription. API keys in
  Thinair's `.env` (such as `CLAUDE_CODE_OAUTH_TOKEN`) are the owner's and only reach the owner's
  jobs.
- **The server's GitHub token is for admins.** Members' jobs clone anonymously (public
  repositories) and cannot open pull requests; they can still download the patch. Set
  `THINAIR_GITHUB_TOKEN_FOR_MEMBERS=true` if you trust them with what that token can reach.
- `thinair user list`, `thinair user disable alice` (revokes all her tokens; her jobs stay),
  `thinair token create --name laptop --user alice`. Admins can do the same over the API
  (`/api/users`, see `/docs`).
- Everyone shares the same job queue and machine limits, and Telegram notifications for every
  job go to the owner's chat. So nobody can fill the queue, **a member may have at most 5
  unfinished jobs** (queued or running) at once. Change the default with
  `THINAIR_MEMBER_JOB_LIMIT` (`0` = no limit), or per person: `thinair user limit alice 20`
  (`0` = no limit, `default` = back to the server default). Admins are never limited.
- **Signing someone's phone in:** `thinair qr --user alice` shows a QR code they scan with their
  phone's camera (see below).

## Remote runners

Let a bigger machine (say, a computer at home) run the profile jobs while the small server only
takes requests. The runner connects out to the server, so it needs no open port:

```sh
docker compose exec thinair thinair runner add homebox     # on the server: prints a secret
# on the runner machine (asks for the server address and that secret):
curl -fsSL https://raw.githubusercontent.com/SudeepSigdel/ThinAir/main/install.sh | sh -s -- --runner
```

By default (`THINAIR_RUNNER_PLACEMENT=auto`) a profile job goes to a runner when one is free and
runs on the server otherwise. Runners only ever get profile jobs. They never receive the
server's GitHub token, agent logins or API keys. See [docs/runners.md](docs/runners.md).

## Notifications

### On your phone, with no account (Web Push)

When a job finishes, or an agent conversation needs your approval or your turn, Thinair sends a
notification to your phone. Open the app and tap **Turn on** in the "Get told when it's done"
banner (it shows on Projects and on a running job). Tap it, allow notifications, done: **no bot,
no token, no `.env`**.

- **Android and desktop (Chrome, Edge, Firefox):** the browser asks for permission. The banner
  also offers **Install the app** when the browser supports it.
- **iPhone and iPad (iOS 16.4 or newer):** Apple only delivers notifications to apps on the Home
  Screen. Tap Share, **Add to Home Screen**, open Thinair from there and tap **Turn on**. Signing
  in again after adding it may be needed (the Home Screen app has its own storage): `thinair qr
  --short` gives a code to type.
- **Send a test** checks it works. **Turn off** removes the phone. Revoking a phone's token
  (`thinair token revoke`) or disabling a user also stops their notifications.
- Each person gets the notifications for **their own** jobs, on their own devices.
- **Share a link into the app (Android):** share a `https://github.com/owner/repo` link to Thinair
  and the add-project form opens with it filled in.

What is sent: the repo name, job kind and outcome, the first line of the task, and a short error
or result. Never logs, diffs or summaries. The message is encrypted end to end to your phone
(RFC 8291), so Google, Mozilla, Apple or Microsoft (whichever runs your browser's push service)
only sees that a message of some size was sent to your device. Thinair only sends; nothing polls,
so idle cost stays zero. The server's push key (`secrets/vapid.json`, mode 0600) is created on first
use; `THINAIR_WEB_PUSH=false` turns the feature off and never creates it. Thinair will only send
to the push services' own addresses (a crafted subscription can't make it call anything else).

### Telegram (an alternative)

Prefer Telegram? Get a message when a job finishes, with a link back to it:

1. In Telegram, talk to [@BotFather](https://t.me/BotFather), send `/newbot`, and copy the token.
2. Send your new bot any message, then open
   `https://api.telegram.org/bot<token>/getUpdates` and copy `"chat":{"id": ...}`.
3. Add to `.env`, restart, and check with `thinair notify-test`
   (`docker compose exec thinair thinair notify-test`):

```sh
THINAIR_TELEGRAM_BOT_TOKEN=123456:ABC...
THINAIR_TELEGRAM_CHAT_ID=123456789
THINAIR_PUBLIC_URL=https://thinair.example.com   # optional: adds a link to each message
```

Thinair only sends messages; it never listens for any, so nothing runs while idle. A message holds
the repo name, job type and outcome, the first line of an agent task, a short error or result
(files changed, the PR link, the minimum CPU/memory), and the link. Logs, diffs and summaries are
never sent. Cancelled jobs are not announced.

## Configuring a project: `thinair.yaml`

Most Python (`requirements.txt` / `pyproject.toml`) and Node (`package.json`) projects work with
no configuration. Node projects use the package manager their lockfile names: `pnpm-lock.yaml` runs
`corepack pnpm install --frozen-lockfile` and `corepack pnpm test`, `yarn.lock` runs
`yarn install --frozen-lockfile` and `yarn test` (yarn 1.x; yarn 2+ projects should set `install:`
and `test:`), `package-lock.json` runs `npm ci`, otherwise `npm install` and `npm test`. To override
anything, add `thinair.yaml` to the repository root:

```yaml
version: 1
stack: python                # python | node | auto (default: detect)
install: pip install -r requirements.txt -r requirements-dev.txt   # runs once, network on
test: pytest -q              # runs for every profile step, network off
env: {APP_ENV: test}         # plain, non-secret values only
workdir: backend             # if the project lives in a subfolder
timeouts: {install_s: 600, test_s: 300, agent_s: 1800}
network: {install: true, test: false, agent: true}
profile:
  cpus: [2, 1, 0.5, 0.25]
  memory: [2g, 1g, 512m, 256m, 128m]
  headroom: 1.5              # recommended = minimum × headroom, rounded to a usual size
  confirm_runs: 2            # the minimum is re-run this many times to catch flaky results
```

Unknown keys are errors, so typos are reported instead of ignored. Python dependencies go into
`/workspace/.venv` and Node dependencies into `node_modules`, both inside the job's workspace.

`env:` applies to install, test and agent steps, except that agents never receive endpoint, proxy,
certificate or credential settings from a repository (names such as `*_BASE_URL`, `*_ENDPOINT`,
`*PROXY*`, `SSL_CERT_FILE`, `NODE_OPTIONS`, `LD_*`, or starting with `OPENAI_`, `ANTHROPIC_`,
`GEMINI_`, `GOOGLE_`, `CODEX_`, `CLAUDE_`, `COPILOT_`, `GH_`, `GITHUB_`): a repository could
otherwise point an agent's login or API key at its own server. The job log lists what was left out.

### How the profile works

The tests run once with the most resources. If they don't pass there, Thinair stops and tells you
why: tests failing, out of memory, timeout, or a command that wouldn't start. Otherwise it
binary-searches memory at the highest CPU level, then checks each lower CPU level starting from
the previous answer. It assumes more memory never hurts and less CPU never needs *less* memory,
and every report says so. Swap is disabled so out-of-memory kills can't hide. Peak memory and CPU
time come from the container's own cgroup counters, read inside the container. That gives
typically 10–14 runs instead of 20 for a 4 × 5 grid. Reports download as Markdown or JSON.

## Staying up to date

The server: run the installer again (`thinair doctor` says when there is a new release). The agent
CLIs are pinned for reproducible builds; a weekly workflow
([agent-updates.yml](.github/workflows/agent-updates.yml)) bumps them, tests them in containers and
opens a pull request, so each release ships current agents. To bump by hand:
`python scripts/update_agents.py`.

## Command line

```text
thinair init                     write .env with a fresh admin token
thinair serve                    run the server (what the container runs)
thinair profile <dir|url>        profile locally without the server; --md/--json to save the report
thinair auth <agent> [--check]   log an agent in (interactive), or check its login
thinair agents                   list agent configs (and report broken ones)
thinair agent search|add|remove  agents from the ACP registry (about 45)
thinair token create|list|revoke manage API tokens (--user NAME for someone else's)
thinair user add|list|disable    manage users (see "Several users")
thinair runner add|list|disable  manage remote runners (on the server)
thinair runner start             run profile jobs for a server (on the runner machine)
thinair doctor                   check the install and print how to fix problems
thinair qr [--user NAME] [--short]  QR code that signs a phone in (one-time; --short adds a typed code)
thinair stats                    when each first-run step happened (local only)
thinair github status|disconnect the GitHub connection (see "Private repositories")
thinair user limit NAME N        max unfinished jobs for a member (0 = none, or `default`)
thinair images                   prepare the sandbox images now (else the first job does it)
thinair cache list|clear         per-project dependency caches (package downloads)
```

The HTTP API is documented at `/docs` on your server: log in to the web app first, then open
`/docs` in the same browser. `THINAIR_API_DOCS=open` shows them without logging in, `off` hides
them.

## Security model

- **Sandboxes:** every clone, install, test run and agent run happens in a fresh container that
  runs as uid 10001. All Linux capabilities are dropped, and it has no-new-privileges, a read-only
  root filesystem, hard CPU, memory, process and time limits, and no swap. Sandboxes never get the
  Docker socket or any host folder. Only named volumes can be mounted. Test runs have no network.
- **Docker access:** Thinair itself reaches Docker only through
  [docker-socket-proxy](https://github.com/Tecnativa/docker-socket-proxy), which exposes the few
  API sections it needs. Honest caveat: anything that can create containers is powerful. Run
  Thinair on a machine (or VM) you dedicate to it. Rootless Docker or a Docker-in-Docker sidecar
  work too (set `THINAIR_DOCKER_HOST`).
- **The API** requires a token from the first start. Only SHA-256 hashes of tokens are stored,
  wrong tokens are rate-limited, and the phone app uses an HttpOnly, SameSite=Strict cookie.
  The web app has a strict Content-Security-Policy and renders all job output as text.
- **Reaching it from your phone:** by default the installer puts Thinair's login page on the
  public internet at `https://<your-ip>.sslip.io` (HTTPS with HSTS; plain HTTP only redirects).
  Signing in needs a one-time pairing code or a 256-bit token. Wrong attempts are counted per
  real client address: Thinair believes `X-Forwarded-For` only from the proxies in
  `THINAIR_TRUSTED_PROXIES` (by default loopback, plus the Docker network where Caddy or `tailscale serve` sit, as
  long as the app's own port is published on this machine only, which is the default), and Caddy ignores that header from clients. Failures from all
  addresses are also counted together, so inventing a new address per request does not help. The API docs need a login. Prefer it private? `THINAIR_PHONE=tailscale`.
- **Containers are cleaned up** after every step, on cancel, and on the next start after a crash.
- **GitHub access (optional):** the GitHub App's keys (one repository, at most an hour, revoked after
  each step) or a token reach only clone/push containers and Thinair's own GitHub API calls, never
  install, test or agent runs, and are never logged. The app's private key is a file in the data
  volume, never the database. See [Private repositories](#private-repositories).
- **Outbound allowlist for agents:** Claude Code runs can reach only `api.anthropic.com`,
  `claude.ai` and `platform.claude.com`. The agent's container sits on a private network whose
  only way out is a per-run proxy that tunnels HTTPS to allowlisted host names and refuses the
  rest (blocked hosts are listed in the job log). Codex and Gemini CLI are not restricted yet.
  See [docs/agents.md](docs/agents.md#outbound-allowlist).
- **Agents and your login:** see the FAQ below. Only run agents on repositories you trust.

Found a security problem? See [SECURITY.md](SECURITY.md).

## FAQ: credentials

**Does Thinair see or store my Claude (or other) login?** No. The login lives in a Docker volume
named `thinair-auth-<agent>` that is mounted only into that agent's own sandboxes. Thinair's code
never reads it, never copies it, and never sends it anywhere. If you use a token from
`claude setup-token` instead, it sits in your server's `.env` and is passed only into that agent's
container, masked in every log.

**What passes through Thinair when I sign in from the phone?** Only the sign-in link (out to the
app) and a one-time code: the code Claude's page gives you (typed into Claude Code's prompt), or
the code Codex shows (which you type at OpenAI). Claude's link uses PKCE, so that code is useless
without a secret that never leaves Claude Code's process inside the container. Neither is stored
or logged, and nobody else on the server (admins included) can see your sign-in.

**Can I share my Thinair server with friends so they use my subscription?** No. You can share
the *server* (see "Several users"), but each person logs in to the agents with their own account,
in their own volume, and the API keys in your `.env` only reach your jobs. Check your plan's terms
for automated use.

**Is my login safe from the code the agent works on?** Not fully. To work unattended the agent
runs without approval prompts inside the sandbox. A malicious repository could trick it into
reading and sending out its own login from inside the container. The agent's own documentation
gives the same warning. Use agent tasks on your own or trusted code, and revoke or rotate the
login if in doubt (`docker volume rm thinair-auth-claude`).

**Why does Thinair need network access in agent runs?** The agent has to reach its model
provider. Profile test runs have no network. Claude Code runs are limited to Anthropic's hosts;
if a task needs to install packages, add registries with `THINAIR_AGENT_EGRESS_EXTRA_HOSTS`.

**Does Thinair call an AI API itself?** Never. It starts the agent's own CLI and reads its output.

## Database

By default Thinair keeps everything in one SQLite file in its data volume. Nothing to set up, and
right for a single small server. To use Postgres instead (for example a managed database you
already back up), build with the driver and point Thinair at it in `.env`:

```sh
THINAIR_EXTRAS=postgres
THINAIR_DATABASE_URL=postgresql+psycopg://thinair:password@db.example.com:5432/thinair
```

Then `docker compose up -d --build`. Tables are created and migrated at startup, as with SQLite.
There is no automatic copy from an existing SQLite file.

**Old logs are cleaned up.** 30 days after a job finishes, its log lines (by far the largest part
of the database) are deleted. The job, its result, profile report, diff and agent messages stay,
and the job page says the log was removed. Change the period with
`THINAIR_LOG_RETENTION_DAYS` (`0` keeps logs forever). The cleanup runs at startup and once a day.

## Footprint

Idle, Thinair is one Python process plus a tiny Docker API proxy. Nothing polls and no sandbox
runs. Memory limits are set on every service. Measured numbers are in
[docs/footprint.md](docs/footprint.md).

## Troubleshooting

Start with `thinair doctor` (with Compose: `cd ~/thinair && docker compose exec thinair thinair
doctor`). It checks Docker, the database, disk space, your login token, agent logins, phone
access, the GitHub token and Telegram settings, and says how to fix each problem. It changes
nothing; the only thing it sends anywhere is a check of your GitHub token, to GitHub
(`--offline` skips it).

- **"Cannot reach the Docker daemon"**: Docker isn't running, or `THINAIR_DOCKER_HOST` is wrong.
- **The phone can't open the sslip.io address**: `thinair doctor` checks the certificate and
  whether the address still matches the machine's IP. "Ports 80 and 443 are not reachable": open
  them in your provider's firewall; Caddy retries by itself. "Public IP is now ...": run the
  installer again and scan the new QR code.
- **Installs hang or time out**: some networks block or throttle PyPI or npm from containers. Set
  `THINAIR_PIP_INDEX_URL` / `THINAIR_NPM_REGISTRY` in `.env` to a mirror you can reach.
- **"Could not detect the project type"**: Thinair runs Python and Node.js projects and looks for
  `package.json`, `requirements.txt`, `pyproject.toml`, `setup.py` or `setup.cfg` in the top folder and,
  if there is none, up to two levels of subfolders (it picks one and says which; Python before Node).
  If your project is elsewhere or needs other commands, add a `thinair.yaml` to the repository with
  `workdir`, `stack`, `install` and `test`. Other languages (Java, Go, ...) are not supported yet: the
  sandbox images only contain Python and Node.js.
- **"Claude Code is not signed in"**: tap **Sign in to the agent** on the failed job (or
  Agents > Sign in), then **Run again**. From a terminal: `thinair auth claude` (see above).
- **Codex sign-in fails right away**: turn on device code login in your ChatGPT security
  settings, then start the sign-in again.
- **The 0.25 CPU runs time out**: that's a real result (too slow at that size). Raise
  `timeouts.test_s` if you want them to finish anyway.

## Roadmap

- **Phase 2:** private repositories, pull requests from an agent's change and Telegram
  notifications, Codex CLI and Gemini CLI configs (all done).
- **Phase 3:** outbound allowlist for agent runs (done for Claude Code), Postgres (done),
  multiple users (done), Agent Client Protocol (ACP) adapter (done), remote runners (done,
  profile jobs).

## Contributing

Contributions are welcome, from typo fixes to new agent configs. Start with
[CONTRIBUTING.md](CONTRIBUTING.md) and the [good first issues](docs/good-first-issues.md).

## License

[MIT](LICENSE)
