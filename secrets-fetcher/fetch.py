"""Fetch infra/secrets from AWS Secrets Manager and write one service's login files.

Runs inside the stock python:3.12-alpine image (no pip install, no build):
it uses only the Python standard library. Credentials come from the EC2
instance's IAM role through the instance metadata service (IMDSv2).

Environment:
  SERVICE      "redis" or "postgres"
  SECRET_NAME  default "infra/secrets"
  AWS_REGION   e.g. "ap-south-1"
  OUT_DIR      default "/secrets" (a Docker volume shared with the service)
  OWNER_UID    uid that must read the files (redis: 999, postgres alpine: 70)

Writes (mode 0600, owned by OWNER_UID):
  redis:    username, password, users.acl (password only as a SHA-256 hash)
  postgres: user, password, db
"""
import datetime, hashlib, hmac, json, os, re, sys, urllib.error, urllib.request

SERVICE = os.environ.get("SERVICE", "")
SECRET_NAME = os.environ.get("SECRET_NAME", "infra/secrets")
REGION = os.environ.get("AWS_REGION", "")
OUT_DIR = os.environ.get("OUT_DIR", "/secrets")
OWNER_UID = int(os.environ.get("OWNER_UID", "0"))
IMDS = "http://169.254.169.254"

NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
# URL-safe characters only, so passwords work unescaped in connection URLs.
PASS_RE = re.compile(r"^[A-Za-z0-9._~-]{16,128}$")
KEYS = {"redis": ("username", "password"),
        "postgres": ("username", "password", "database")}


def fail(msg):
    sys.exit(f"secret {SECRET_NAME}: {msg}")


# ---------- AWS credentials from the instance's IAM role (IMDSv2) ----------
def _imds(path, token=None, method="GET"):
    headers = ({"X-aws-ec2-metadata-token": token} if token
               else {"X-aws-ec2-metadata-token-ttl-seconds": "300"})
    req = urllib.request.Request(IMDS + path, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=3) as r:
        return r.read().decode()


def credentials():
    if os.environ.get("AWS_ACCESS_KEY_ID"):          # explicit keys (testing only)
        return (os.environ["AWS_ACCESS_KEY_ID"], os.environ["AWS_SECRET_ACCESS_KEY"],
                os.environ.get("AWS_SESSION_TOKEN"))
    try:
        token = _imds("/latest/api/token", method="PUT")
        role = _imds("/latest/meta-data/iam/security-credentials/", token).strip().splitlines()[0]
        c = json.loads(_imds(f"/latest/meta-data/iam/security-credentials/{role}", token))
    except (urllib.error.URLError, OSError, IndexError, ValueError) as e:
        fail("could not get AWS credentials from the instance's IAM role "
             f"(is infra-ec2-role attached? README Step 6): {e}")
    return c["AccessKeyId"], c["SecretAccessKey"], c.get("Token")


# ---------- Secrets Manager GetSecretValue, signed with AWS Signature V4 ----------
def _hmac(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def signed_request(access_key, secret_key, session_token, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    amz_date, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    host = f"secretsmanager.{REGION}.amazonaws.com"
    body = json.dumps({"SecretId": SECRET_NAME}).encode()
    headers = {"content-type": "application/x-amz-json-1.1",
               "host": host,
               "x-amz-date": amz_date,
               "x-amz-target": "secretsmanager.GetSecretValue"}
    if session_token:
        headers["x-amz-security-token"] = session_token
    signed = ";".join(sorted(headers))
    canonical = "\n".join(["POST", "/", "",
                           "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)),
                           signed, hashlib.sha256(body).hexdigest()])
    scope = f"{date}/{REGION}/secretsmanager/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                         hashlib.sha256(canonical.encode()).hexdigest()])
    key = _hmac(_hmac(_hmac(_hmac(("AWS4" + secret_key).encode(), date), REGION),
                      "secretsmanager"), "aws4_request")
    sig = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
                                f"SignedHeaders={signed}, Signature={sig}")
    return f"https://{host}/", headers, body


def load_secret():
    if not REGION:
        fail("AWS_REGION is not set")
    url, headers, body = signed_request(*credentials())
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            resp = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        fail(f"AWS Secrets Manager refused the request ({e.code}): {detail}")
    except (urllib.error.URLError, OSError) as e:
        fail(f"could not reach AWS Secrets Manager in {REGION}: {e}")
    try:
        return json.loads(resp["SecretString"])
    except (KeyError, json.JSONDecodeError) as e:
        fail(f"is not valid JSON like secrets.example.json ({e})")


# ---------- Validate and write ----------
def validate(s):
    section = s.get(SERVICE) if isinstance(s, dict) else None
    if not isinstance(section, dict):
        fail(f'has no "{SERVICE}" section (see secrets.example.json)')
    for k in KEYS[SERVICE]:
        if not isinstance(section.get(k), str) or not section[k]:
            fail(f'"{SERVICE}.{k}" is missing or empty')
    for k in ("username", "database"):
        if k in KEYS[SERVICE] and not NAME_RE.match(section[k]):
            fail(f'"{SERVICE}.{k}" must be lowercase letters, digits or _, starting with a letter or _')
    if section["password"] == "CHANGE_ME":
        fail(f'"{SERVICE}.password" is still CHANGE_ME: put a real password in the secret')
    if not PASS_RE.match(section["password"]):
        fail(f'"{SERVICE}.password" must be 16-128 characters of A-Z a-z 0-9 . _ ~ -')
    return section


def write(name, text):
    path = os.path.join(OUT_DIR, name)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chown(tmp, OWNER_UID, -1)   # owner only; files are 0600
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def main():
    if SERVICE not in KEYS:
        sys.exit('SERVICE must be "redis" or "postgres"')
    sec = validate(load_secret())
    if SERVICE == "redis":
        pw_hash = hashlib.sha256(sec["password"].encode()).hexdigest()
        write("username", sec["username"])
        write("password", sec["password"])
        write("users.acl", "user default off\n"
                           f"user {sec['username']} on #{pw_hash} ~* &* +@all\n")
    else:
        write("user", sec["username"])
        write("password", sec["password"])
        write("db", sec["database"])
    print(f"Loaded {SERVICE} login for user '{sec['username']}' from secret {SECRET_NAME}")


if __name__ == "__main__":
    main()
