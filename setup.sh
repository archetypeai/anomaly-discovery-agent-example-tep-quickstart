#!/usr/bin/env bash
# One-step setup: Git LFS data, a Python virtual environment, requirements, and .env.
#
#     ./setup.sh
#
# Safe to rerun. The API key comes from your environment (ATAI_API_KEY) or, when run
# in a terminal, from a hidden prompt; it is written to .env and never printed. The
# endpoint is found by asking production and the free trial which accepts the key
# (ATAI_API_ENDPOINT, when set, is tried first).
#
# Exit status: 0 ready, 2 set up but the API key is missing (Stages 0-3 still work),
# 3 the key was rejected by every deployment (it is removed from .env, so the next run
# in a terminal asks for one again), 4 your shell sets ATAI_API_KEY or ATAI_API_ENDPOINT
# to a different value than .env (the shell's would win; it says what to unset), 5 set up
# but no deployment answered, so the key is not confirmed (rerun ./setup.sh to check it).
set -euo pipefail
cd "$(dirname "$0")"

say() { printf '%s\n' "$*"; }

# 1. Git LFS: the prepared and role files in data/ are LFS objects.
if ! command -v git-lfs >/dev/null 2>&1; then
    say "Git LFS is not installed. Install it (macOS: brew install git-lfs), then rerun ./setup.sh."
    exit 1
fi
if head -c 40 data/roles/library/tep_ref_normal_sim001.csv | grep -q "git-lfs.github.com"; then
    say "fetching the LFS data files (~135 MB)"
    git lfs install --local >/dev/null
    git lfs pull
fi
say "data: LFS files present"

# 2. Python virtual environment and requirements. Prefer the newest Python 3.10+ on PATH:
#    macOS's stock python3 (3.9, with an old pip) is too old. pyreadr is not installed
#    here: only Stage 0's download needs it (requirements-download.txt).
if [ ! -x .venv/bin/python ]; then
    py=""
    for c in python3.13 python3.12 python3.11 python3.10 python3; do
        if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
            py="$c"; break
        fi
    done
    if [ -z "$py" ]; then
        say "Python 3.10 or newer is needed (macOS: brew install python), then rerun ./setup.sh."
        exit 1
    fi
    say "creating .venv with $py"
    "$py" -m venv .venv
    .venv/bin/python -m pip install -q --disable-pip-version-check --upgrade pip
fi
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt
say "python: .venv ready ($(.venv/bin/python --version))"

# 3. .env: copy the example once, then fill the key and endpoint without echoing them.
[ -f .env ] || cp .env.example .env

key="${ATAI_API_KEY:-}"
endpoint="${ATAI_API_ENDPOINT:-}"
current_key="$(sed -n 's/^ATAI_API_KEY=//p' .env | head -1)"
if [ -z "$key" ] && { [ -z "$current_key" ] || [ "$current_key" = "sk_your_key_here" ]; } && [ -t 0 ]; then
    read -r -s -p "ATAI_API_KEY (input hidden, Enter to skip): " key; echo
fi

# Write the key and endpoint, then find the deployment the key belongs to: a key is
# accepted (200) only by its own deployment and gets 401 from the others, so a
# free-trial key works without anyone setting the free trial's endpoint by hand.
check_key() {
ATAI_SETUP_KEY="$1" ATAI_SETUP_ENDPOINT="$endpoint" .venv/bin/python - <<'EOF'
import os, re, sys, urllib.error, urllib.request

DEPLOYMENTS = {"production": "https://platform.u1.archetypeai.app",
               "free trial": "https://try.archetypeai.app/api"}
env = open(".env").read()


def get(name):
    m = re.search(rf"^{name}=(.*)$", env, flags=re.M)
    return m.group(1).strip() if m else ""


def put(name, value):
    global env
    line = f"{name}={value}"
    env = re.sub(rf"^{name}=.*$", lambda _: line, env, count=1, flags=re.M) \
        if re.search(rf"^{name}=", env, flags=re.M) else env.rstrip("\n") + f"\n{line}\n"


def clean(key):
    """The key without what a hidden prompt can pick up around it: arrow-key and
    paste escape sequences, spaces, a stray newline. Those make every request a 400."""
    key = re.sub(r"\x1b(\[[0-9;?]*[ -/]*[@-~]|O[@-~])", "", key)
    return "".join(c for c in key if 32 < ord(c) < 127)


for name, given in (("ATAI_API_KEY", clean(os.environ["ATAI_SETUP_KEY"])),
                    ("ATAI_API_ENDPOINT", os.environ["ATAI_SETUP_ENDPOINT"])):
    if given:
        put(name, given)
if clean(get("ATAI_API_KEY")) != get("ATAI_API_KEY"):   # a key an earlier run stored uncleaned
    put("ATAI_API_KEY", clean(get("ATAI_API_KEY")))
open(".env", "w").write(env)

key, endpoint = get("ATAI_API_KEY"), get("ATAI_API_ENDPOINT").rstrip("/")
if not key or key == "sk_your_key_here":
    sys.exit(2)


def label(url):
    return next((n for n, u in DEPLOYMENTS.items() if u == url), url)


def accepts(base):
    """True/False for the key on this endpoint; a short reason when it can't be checked."""
    api = re.sub(r"/api$", "", base) + "/api"
    req = urllib.request.Request(f"{api}/agents/blueprints/ad", headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=20):
            return True
    except urllib.error.HTTPError as e:
        return False if e.code in (401, 403) else f"HTTP {e.code}"
    except Exception as e:
        return f"no answer ({type(e).__name__})"


candidates = [endpoint] + [u for u in DEPLOYMENTS.values() if u.rstrip("/") != endpoint]
results = {u: accepts(u) for u in candidates}
good = next((u for u in candidates if results[u] is True), None)
if good is None:
    unchecked = [f"{label(u)}: {r}" for u, r in results.items() if r is not False]
    if unchecked:
        print(f"env: the key could not be checked ({'; '.join(unchecked)}), so it is NOT confirmed; "
              f"keeping ATAI_API_ENDPOINT={endpoint}")
        sys.exit(5)
    # Drop the rejected key, so the next run in a terminal asks for one instead of reusing it.
    put("ATAI_API_KEY", "")
    open(".env", "w").write(env)
    print("The API key was rejected by production and by the free trial (removed from .env): "
          "check it and run ./setup.sh again in your terminal.")
    sys.exit(3)
if good != endpoint:
    put("ATAI_API_ENDPOINT", good)
    open(".env", "w").write(env)
print(f"env: the key works on {label(good)}; .env has ATAI_API_KEY (hidden) and ATAI_API_ENDPOINT={good}")
EOF
}

# In a terminal, a rejected key asks for another; Enter skips (no key yet).
while :; do
    set +e
    check_key "$key"
    status=$?
    set -e
    { [ "$status" = 3 ] && [ -t 0 ]; } || break
    read -r -s -p "ATAI_API_KEY, try again (input hidden, Enter to skip): " key; echo
done

if [ "$status" = 2 ]; then
    say ""
    say "Almost done: no API key yet (needed from Stage 4 on). In your own terminal, run"
    say "  cd \"$PWD\" && ./setup.sh"
    say "and type the key at the hidden prompt (production or free trial: the endpoint is found for you)."
    exit 2
fi
[ "$status" = 0 ] || [ "$status" = 5 ] || exit "$status"

# The Python stages and app-serving/ read .env only for variables the shell has not set,
# so a shell value that differs from .env would still be used. Name it, never print it.
stale=""
for name in ATAI_API_KEY ATAI_API_ENDPOINT; do
    shell_value="${!name:-}"
    if [ -n "$shell_value" ] && [ "$shell_value" != "$(sed -n "s/^$name=//p" .env | head -1)" ]; then
        stale="$stale $name"
    fi
done
if [ -n "$stale" ]; then
    say ""
    say "Your shell sets$stale to a different value than .env, and the shell's value wins."
    say "Run this, then the stages will use .env:"
    say "  unset$stale"
    say "(and remove it from your shell profile if it is exported there)"
    exit 4
fi
if [ "$status" = 5 ]; then
    say "set up, but the key is not confirmed: rerun ./setup.sh once the platform answers"
    exit 5
fi
say "ready: source .venv/bin/activate"
