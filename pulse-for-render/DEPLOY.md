# Keep Pulse online for free — Render

Click-by-click. About 15 minutes. No credit card if you stay on **Free**.

## 1. GitHub (holds the code)

1. Open [github.com/signup](https://github.com/signup) if you don’t have an account.
2. [github.com/new](https://github.com/new)
3. Repository name: `pulse`
4. **Public**
5. **Do not** check “Add a README”
6. **Create repository**

### Put the Pulse folder in that repo

**Easiest (no Terminal):**

1. On the empty repo page click **uploading an existing file**
2. On your computer, open the `pulse` folder
3. Select **everything inside it** (app.py, requirements.txt, the `pulse` folder, `static`, etc.)
4. Drag onto GitHub
5. Commit message: `pulse`
6. **Commit changes**

Do **not** upload `data/settings.json` or `data/pulse.db` if you see them (passwords).

## 2. Render (runs Pulse)

1. Open [render.com](https://render.com) → **Get Started** → sign in with **GitHub**
2. Allow Render to see the `pulse` repo
3. Dashboard → **New +** → **Web Service**
4. Pick the `pulse` repo → **Connect**
5. Fill this in exactly:

| Field | Value |
| --- | --- |
| Name | `pulse` |
| Language | Python 3 |
| Branch | `main` (or `master`) |
| Region | Oregon (or closest) |
| **Root Directory** | leave blank |
| **Build Command** | `pip install -r requirements.txt` |
| **Start Command** | `python app.py` |
| Instance type | **Free** |

6. **Create Web Service** (or Deploy)
7. Wait until the log says `Pulse up on port` or `Uvicorn running`
8. At the top, copy the URL: `https://pulse-xxxx.onrender.com`

First build: 3–8 minutes. If it fails, open **Logs** and send me the red lines.

## 3. Open Pulse

Visit that `onrender.com` URL.

- **Studio** — text the agent in the fake phone  
- **Get a number** — paste Google Voice + Gmail app password again (this is a fresh server)

## 4. Stop it sleeping (still free)

Render Free naps after ~15 minutes idle. Texts sit in Gmail until it wakes.

1. [uptimerobot.com/signUp](https://uptimerobot.com/signUp) (free)
2. **Add New Monitor**
3. Monitor Type: **HTTP(s)**
4. URL: `https://YOUR-APP.onrender.com/api/health`
5. Interval: **5 minutes**
6. Create

That’s it. Pulse now has a URL that survives this Arena chat.

## If something breaks

- **Build failed / Python version** — in Render → Environment add `PYTHON_VERSION` = `3.12.8`
- **Site sleeps, first load is slow** — normal on Free; UptimeRobot helps
- **Google Voice login failed** — App Password, not your real Gmail password
- **I don’t want GitHub** — say so and we’ll do Railway or a zip + another host
