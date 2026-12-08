[README.md](https://github.com/user-attachments/files/36038376/README.md)
# AmiAmi Metallic Gallery checker

Checks AmiAmi for Dragon Quest metal figures that can be **bought or pre-ordered right now**, three times a day.

| Category on the report | AmiAmi series |
|---|---|
| **Metallic Monsters** | ドラゴンクエスト メタリックモンスターズギャラリー |
| **Metallic Items** | ドラゴンクエスト メタリックアイテムズギャラリー (incl. スペシャル) |

Each listed item shows the English name, the Japanese name, the status (In stock / Pre-order / Back-order), the price and a link to its order page. Items marked 🆕 were not available on the previous run.

## Schedule

[cron-job.org](https://console.cron-job.org/) starts the workflow at **09:00, 15:00 and 20:00 Bangkok time** by calling the GitHub API. You can also start a run by hand from the **Actions** tab with **Run workflow**.

### 1. Create a GitHub token

GitHub → Settings → Developer settings → Personal access tokens → **Fine-grained tokens** → Generate new token

* Repository access: **Only select repositories** → this repo
* Permissions → Repository permissions → **Actions: Read and write**
* Copy the token (`github_pat_...`). Keep it secret.

### 2. Create the cron job

console.cron-job.org → **Create cronjob**

| Field | Value |
|---|---|
| URL | `https://api.github.com/repos/<OWNER>/<REPO>/actions/workflows/amiami-check.yml/dispatches` |
| Schedule | Custom: hours **9, 15, 20**, minute **0**, every day |
| Time zone | **Asia/Bangkok** |

In the **Advanced** tab:

| Field | Value |
|---|---|
| Request method | **POST** |
| Header `Accept` | `application/vnd.github+json` |
| Header `Authorization` | `Bearer github_pat_...` |
| Header `X-GitHub-Api-Version` | `2022-11-28` |
| Header `Content-Type` | `application/json` |
| Request body | `{"ref":"main"}` (use your default branch name) |

Press **Test run**. GitHub answers **204 No Content** when the run has started, and it then appears in the Actions tab. Common errors:

* **401**: the token is wrong or has expired.
* **403**: the token is missing the *Actions: Read and write* permission.
* **404**: the owner, repo or workflow file name in the URL is wrong.
* **422**: the `ref` branch doesn't exist.

Fine-grained tokens expire. When yours expires the jobs fail with 401, so create a new token and paste it into the header.

## Where to see the results

* **Actions tab → a run → Summary**: the full report.
* **`results/latest.md`** in the repo, updated by every run (`results/latest.json` has the same data as JSON).
* **Discord**: each run posts the list to your channel. There is one coloured card per category, and each English name links to its order page. If AmiAmi blocks a run, a red ⚠️ warning is posted instead. Setup:
  1. In Discord, open the channel → ⚙️ Edit Channel → **Integrations → Webhooks → New Webhook**, then **Copy Webhook URL**. You need *Manage Webhooks* permission on the server.
  2. In GitHub, go to the repo → Settings → Secrets and variables → Actions → **New repository secret**. Name: `DISCORD_WEBHOOK_URL`, value: the URL you copied.
  3. Treat the webhook URL like a password: anyone who has it can post in that channel.
* **Discord notifications:**
  * When products are available, the post **@mentions you**, so you get a notification.
  * When nothing is available, the post is **silent**: it stays in the channel without a sound or push notification.
  * If a run is blocked, the warning also mentions you. Set the variable `DISCORD_PING_ON_ERROR` = `0` to make it silent.

  Setup:
  1. Discord → User Settings → Advanced → turn on **Developer Mode**.
  2. Right-click your own name → **Copy User ID**. It's a long number.
  3. In GitHub, go to the repo → Settings → Secrets and variables → Actions → **Variables** tab → New repository variable. Name: `DISCORD_USER_ID`, value: the number.
  4. Optional: set the channel's notification setting to **Only @mentions**.

  To ping a role instead of yourself, use `DISCORD_ROLE_ID` (right-click the role → Copy Role ID).
* **Telegram** (optional): secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.

Optional repository **variables** (Settings → Secrets and variables → Actions → Variables):

| Variable | Default | Meaning |
|---|---|---|
| `NOTIFY_MODE` | `all` | `all` = send the list every run, `changes` = only when the list changed |
| `INCLUDE_PREOWNED` | `0` | `1` = also list pre-owned stock |
| `RUNNER` | `ubuntu-latest` | set to `self-hosted` to run on your own machine (see below) |

## Japanese names

The English data comes from amiami.com. The Japanese name comes from the same product on amiami.jp, which uses the same product code. Names that have been found are saved in `data/ja_names.json`, so each item is only looked up once. If amiami.jp refuses a lookup, the report shows *(Japanese name not found)*. You can then type the name into `data/ja_names.json` yourself:

```json
{
  "FIGURE-123456": "ドラゴンクエスト メタリックモンスターズギャラリー スライム"
}
```

## If AmiAmi blocks GitHub

AmiAmi is behind Cloudflare and often blocks data-centre IP addresses, which includes GitHub's own runners. If that happens, the run fails with *"AmiAmi blocked the request"*. In that case, run the job from a home computer with a **self-hosted runner**:

1. Repo → Settings → Actions → Runners → **New self-hosted runner**, and follow the commands for your OS.
2. Add the repository variable `RUNNER` = `self-hosted`.

The workflow and schedule stay the same. Only the computer that does the check changes, and it must be switched on at those times.

## Run locally

```bash
pip install -r requirements.txt
python amiami_checker.py
```
