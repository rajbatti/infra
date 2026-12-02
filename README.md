# infra

Kafka, Redis and PostgreSQL in Docker on **one EC2 instance** in
**ap-south-1 (Mumbai)**. Each one listens only on the instance's localhost,
so programs on the same machine can connect but nothing on the internet can.

| Service    | Address from apps on the instance       | Folder      |
|------------|-----------------------------------------|-------------|
| Kafka      | `localhost:9092`                        | `kafka/`    |
| Redis      | `localhost:6379` (username + password)  | `redis/`    |
| PostgreSQL | `localhost:5432` (username + password)  | `postgres/` |

Everything runs through `docker compose`; there are no shell scripts to run.
The Redis and Postgres usernames and passwords live in **one AWS Secrets
Manager secret named `infra/secrets`**. Docker fetches them each time a
service starts.

```
infra/
├── kafka/
│   ├── docker-compose.yml   # kafka (1 GB limit) + kafka-init (creates topics)
│   └── kafka.env            # every Kafka setting in one file
├── redis/
│   ├── docker-compose.yml   # secrets (fetch login) + redis (256 MB limit)
│   └── redis.conf           # memory, persistence, bind to 127.0.0.1
├── postgres/
│   └── docker-compose.yml   # secrets (fetch login) + postgres (512 MB limit) + password-sync
├── secrets-fetcher/
│   └── fetch.py             # run by the "secrets" containers: reads infra/secrets from AWS
├── aws/
│   └── ec2-read-secret-policy.json  # IAM policy: the instance may read infra/secrets only
├── secrets.example.json     # SAMPLE of the secret's JSON (no real passwords)
├── .gitignore
└── README.md
```

### How the startup works

`docker compose up -d` starts each service's containers in order. The ones
marked "runs once" do their job and exit:

```
redis/     secrets (runs once) ──► redis
           reads infra/secrets from AWS, writes the login into a private volume

postgres/  secrets (runs once) ──► postgres ──► password-sync (runs once)
                                              sets the user's password to
                                              the one in the secret

kafka/     kafka ──► kafka-init (runs once)
                     creates the topics listed in TOPICS
```

No passwords are stored in files on the instance's disk or in git. They
stay in AWS and inside private Docker volumes.

---

## Part A: Prepare the EC2 instance (once)

### Step 1: Launch the instance

In the AWS console, switch the region (top right) to **Asia Pacific (Mumbai)
ap-south-1**, then go to **EC2 → Launch instance**:

| Setting        | Value                                                      |
|----------------|------------------------------------------------------------|
| AMI            | **Amazon Linux 2023** (64-bit x86 or Arm)                  |
| Instance type  | **t3.medium** (2 vCPU, 4 GB). All three fit; see Sizing   |
| Key pair       | create or choose one, and keep the `.pem` file             |
| Storage        | **30 GB gp3** (all data is stored here)                    |
| Security group | inbound **SSH (22) from My IP** only. Do **not** add 9092, 6379 or 5432 |

Note the instance's **Public IPv4 address** after it starts.

### Step 2: Connect over SSH

On your laptop:

```bash
chmod 400 my-key.pem
ssh -i my-key.pem ec2-user@<EC2_PUBLIC_IP>
```

(On Ubuntu AMIs the user is `ubuntu`, not `ec2-user`.)

### Step 3: Install Docker and Docker Compose (on the instance)

**Amazon Linux 2023:**

```bash
sudo dnf update -y
sudo dnf install -y docker git
sudo systemctl enable --now docker          # start Docker now and on every boot
sudo usermod -aG docker ec2-user            # run docker without sudo

# Docker Compose plugin
sudo mkdir -p /usr/local/lib/docker/cli-plugins
sudo curl -SL "https://github.com/docker/compose/releases/latest/download/docker-compose-linux-$(uname -m)" \
  -o /usr/local/lib/docker/cli-plugins/docker-compose
sudo chmod +x /usr/local/lib/docker/cli-plugins/docker-compose

# 2 GB swap file: a safety net on a 4 GB machine (avoids crashes on memory spikes)
sudo dd if=/dev/zero of=/swapfile bs=1M count=2048
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
echo 'vm.swappiness = 10' | sudo tee /etc/sysctl.d/99-swap.conf   # use swap only when really needed

# Recommended by Redis so background saves don't fail under memory pressure
echo 'vm.overcommit_memory = 1' | sudo tee /etc/sysctl.d/99-redis.conf
sudo sysctl --system
```

**Ubuntu 24.04** (use this instead if you chose Ubuntu):

```bash
curl -fsSL https://get.docker.com | sudo sh   # installs Docker + Compose plugin
sudo usermod -aG docker ubuntu
# then run the same 2 GB swap file commands shown above for Amazon Linux
echo 'vm.overcommit_memory = 1' | sudo tee /etc/sysctl.d/99-redis.conf
sudo sysctl --system
```

Then **log out and SSH back in** so the docker group applies, and check:

```bash
docker version
docker compose version
```

### Step 4: Copy the files to the instance

Pick one.

From your laptop with `scp`:

```bash
scp -i my-key.pem -r infra ec2-user@<EC2_PUBLIC_IP>:~/
```

Or on the instance with `git`:

```bash
git clone <your-repo-url> ~/infra
```

---

## Part B: Usernames and passwords (AWS Secrets Manager, once)

### Step 5: Create the secret `infra/secrets`

The secret is one JSON value. It has the same shape as
[secrets.example.json](secrets.example.json):

```json
{
  "redis": {
    "username": "app_redis",
    "password": "<at least 16 characters>"
  },
  "postgres": {
    "username": "app_pg",
    "password": "<at least 16 characters>",
    "database": "app"
  }
}
```

Rules (the `secrets` container stops with a clear message if one is broken):

- **usernames / database**: lowercase letters, digits and `_`, starting with a letter or `_`.
- **passwords**: 16 to 128 characters, only `A-Z a-z 0-9 . _ ~ -` (so they
  work in connection URLs without escaping). `openssl rand -hex 24` makes a good one.

**In the AWS console** (region **ap-south-1**):

1. Open **Secrets Manager → Store a new secret**.
2. Secret type: **Other type of secret**. Click the **Plaintext** tab.
3. Paste the JSON above with your names and two real passwords
   (run `openssl rand -hex 24` twice on your laptop to make them).
4. Encryption key: leave `aws/secretsmanager`. Click **Next**.
5. Secret name: **`infra/secrets`**. Click **Next**, leave rotation off,
   **Next**, then **Store**.

**Or with the AWS CLI on your laptop.** This makes random passwords for you:

```bash
RP=$(openssl rand -hex 24); PP=$(openssl rand -hex 24)
aws secretsmanager create-secret --region ap-south-1 --name infra/secrets \
  --secret-string "{\"redis\":{\"username\":\"app_redis\",\"password\":\"$RP\"},\"postgres\":{\"username\":\"app_pg\",\"password\":\"$PP\",\"database\":\"app\"}}"
```

**To see the passwords later**, open the secret in the console and click
**Retrieve secret value**.

Cost: about **$0.40 per month** for the one secret.

### Step 6: Let the instance read the secret (IAM role)

1. **IAM → Policies → Create policy → JSON**. Paste
   [aws/ec2-read-secret-policy.json](aws/ec2-read-secret-policy.json), replacing
   `<ACCOUNT_ID>` with your 12-digit account ID (top-right menu of the
   console). The region is already `ap-south-1`. Name it `infra-read-secret`.
2. **IAM → Roles → Create role**. Trusted entity: **AWS service → EC2**.
   Attach `infra-read-secret`. Name it `infra-ec2-role`.
3. **EC2 → Instances →** select your instance **→ Actions → Security →
   Modify IAM role**. Choose `infra-ec2-role` and **Update IAM role**.

The instance can now read `infra/secrets` and nothing else. No AWS keys are
stored on the server.

---

## Part C: Start the three services

### Step 7: Kafka

First time only: give the cluster a unique ID.

```bash
cd ~/infra/kafka
docker run --rm apache/kafka:4.0.0 /opt/kafka/bin/kafka-storage.sh random-uuid
```

It prints something like `q1Sh-9_ISia_zwGINzRvyQ`. Paste it into `kafka.env`:

```bash
nano kafka.env        # set CLUSTER_ID=<the value printed above>
```

Do not change `CLUSTER_ID` after Kafka has started once, because the stored
data is tied to it.

Topics are listed in `kafka/docker-compose.yml` under `kafka-init`, as
`name:partitions:retention-hours` separated by spaces:

```yaml
      TOPICS: "ws-events:10:168"        # e.g. "ws-events:10:168 audit:3:24"
```

Start:

```bash
docker compose up -d
docker compose ps                 # wait ~30 s until kafka shows (healthy)
docker compose logs kafka-init    # shows the created topics
```

### Step 8: Redis

```bash
cd ~/infra/redis
docker compose up -d
docker compose ps                 # wait until redis shows (healthy)
docker compose logs secrets       # "Loaded redis login for user 'app_redis' ..."
```

### Step 9: PostgreSQL

```bash
cd ~/infra/postgres
docker compose up -d
docker compose ps                 # wait until postgres shows (healthy)
docker compose logs secrets password-sync
```

On this first start Postgres creates the user, password and database from
the secret.

After a reboot, all three start on their own: Docker is enabled at boot
and every container has `restart: unless-stopped`.

---

## Part D: Test

### Step 10: Kafka

Open two SSH sessions to the instance.

Session 1 (consumer: waits for messages):

```bash
docker exec -it kafka /opt/kafka/bin/kafka-console-consumer.sh \
  --bootstrap-server localhost:9092 --topic ws-events --from-beginning
```

Session 2 (producer: type a line, press Enter):

```bash
docker exec -it kafka /opt/kafka/bin/kafka-console-producer.sh \
  --bootstrap-server localhost:9092 --topic ws-events
> hello kafka
```

`hello kafka` appears in session 1. Press `Ctrl+C` in both to stop.

### Step 11: Redis

Open `redis-cli`, logged in as the user from the secret:

```bash
docker exec -it redis sh -c 'REDISCLI_AUTH="$(cat /secrets/password)" redis-cli -h 127.0.0.1 --user "$(cat /secrets/username)" --no-auth-warning'
```

At the `127.0.0.1:6379>` prompt:

```
ping                 → PONG
set hello world      → OK
get hello            → "world"
exit
```

Check that logging in **without** a username is refused:

```bash
docker exec redis redis-cli -h 127.0.0.1 ping      # NOAUTH Authentication required
```

### Step 12: PostgreSQL

Open `psql`, logged in as the user and database from the secret:

```bash
docker exec -it postgres sh -c 'psql -U "$(cat /secrets/user)" -d "$(cat /secrets/db)"'
```

At the `app=#` prompt:

```sql
CREATE TABLE test (id serial PRIMARY KEY, msg text);
INSERT INTO test (msg) VALUES ('hello postgres');
SELECT * FROM test;
\q
```

### Step 13: Confirm all three are healthy and private

On the instance:

```bash
docker ps --format 'table {{.Names}}\t{{.Status}}'
sudo ss -tlnp | grep -E ':(9092|6379|5432)\b'    # every line must show 127.0.0.1 or [::1], never 0.0.0.0
```

On your laptop (each must time out or be refused):

```bash
nc -vz -w 3 <EC2_PUBLIC_IP> 9092
nc -vz -w 3 <EC2_PUBLIC_IP> 6379
nc -vz -w 3 <EC2_PUBLIC_IP> 5432
```

---

## Part E: Connect your applications

### Step 14: Connection settings

Programs **running on the same EC2 instance** connect to `localhost`, using
the names and passwords from the secret (shown here with the sample names):

```
Kafka     bootstrap.servers = localhost:9092                      (no password)
Redis     redis://app_redis:<redis password>@localhost:6379/0
Postgres  postgresql://app_pg:<postgres password>@localhost:5432/app
```

Redis needs **both** the username and the password; the nameless default
login is switched off.

Python example (`pip install confluent-kafka redis psycopg[binary]`):

```python
from confluent_kafka import Producer, Consumer
import redis, psycopg

# Kafka
p = Producer({"bootstrap.servers": "localhost:9092"})
p.produce("ws-events", b"hello"); p.flush()
c = Consumer({"bootstrap.servers": "localhost:9092",
              "group.id": "my-app", "auto.offset.reset": "earliest"})
c.subscribe(["ws-events"])

# Redis
r = redis.Redis(host="localhost", port=6379,
                username="app_redis", password="<redis password>")
r.set("key", "value")

# Postgres
with psycopg.connect("postgresql://app_pg:<postgres password>@localhost:5432/app") as conn:
    print(conn.execute("SELECT 1").fetchone())
```

If the app **runs in its own Docker container** on the same instance, add
**`network_mode: host`** to that service. Without it, `localhost` inside the
container means the container itself, not the EC2 host, and connections are
refused:

```yaml
services:
  consumer:
    build: .
    network_mode: host        # required to reach localhost:9092 / 6379 / 5432
    environment:
      KAFKA_BOOTSTRAP: localhost:9092
```

### Step 15 (optional): Use them from your laptop

Use an SSH tunnel. The ports stay closed in the security group:

```bash
ssh -i my-key.pem -N \
  -L 9092:localhost:9092 \
  -L 6379:localhost:6379 \
  -L 5432:localhost:5432 \
  ec2-user@<EC2_PUBLIC_IP>
```

While that runs, tools on your laptop (DBeaver, RedisInsight, etc.) can
connect to `localhost` on those ports with the same settings.

---

## Day-to-day commands

Run each set inside that service's folder (`~/infra/kafka`, `~/infra/redis`, `~/infra/postgres`).

**Any service**

| Task                         | Command |
|------------------------------|---------|
| Status / health              | `docker compose ps -a` (`-a` also shows the run-once containers) |
| Live logs                    | `docker compose logs -f` |
| Stop (data kept)             | `docker compose down` |
| Start                        | `docker compose up -d` |
| Apply config or secret changes | `docker compose up -d --force-recreate` |
| Memory / CPU of all containers | `docker stats` |
| Disk used by data volumes    | `docker system df -v` |
| **Wipe all data** (careful)  | `docker compose down -v` |

**Kafka**

| Task                         | Command |
|------------------------------|---------|
| Add a topic                  | add it to `TOPICS` in kafka/docker-compose.yml, then `docker compose up -d` |
| List topics                  | `docker exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list` |
| Describe a topic             | `docker exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --describe --topic ws-events` |
| Add partitions (can't reduce)| `docker exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --alter --topic ws-events --partitions 20` |
| Consumer group lag           | `docker exec kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --all-groups` |
| Delete a topic               | remove it from `TOPICS`, then `docker exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --delete --topic ws-events` |

Changing a topic's numbers in `TOPICS` does not change an existing topic.
`kafka-init` only creates topics that don't exist yet. Use the commands above
for existing topics.

**Redis.** Open `redis-cli` with the Step 11 command, then type:

| Task                         | In `redis-cli` |
|------------------------------|---------|
| Memory use                   | `info memory` |
| Number of keys               | `dbsize` |
| List users                   | `acl list` |
| Save a snapshot now          | `save`, then on the instance: `docker cp redis:/data/dump.rdb ./redis-$(date +%F).rdb` |

**PostgreSQL**

| Task                         | Command |
|------------------------------|---------|
| Open psql                    | the Step 12 command |
| List databases / tables      | `\l` and `\dt` inside psql |
| Active connections           | `SELECT count(*) FROM pg_stat_activity;` inside psql |
| Back up                      | `docker exec postgres sh -c 'pg_dump -U "$(cat /secrets/user)" -d "$(cat /secrets/db)" -Fc' > db-$(date +%F).dump` |
| Restore                      | `docker exec -i postgres sh -c 'pg_restore -U "$(cat /secrets/user)" -d "$(cat /secrets/db)" --clean' < db-2026-12-03.dump` |

Copy backups off the instance (e.g. `aws s3 cp db-2026-12-03.dump s3://<bucket>/`).
A backup that exists only on the same EBS volume is lost with it.

### Change a username or password

1. Edit the secret: console → Secrets Manager → `infra/secrets` →
   **Retrieve secret value → Edit**, then **Save**.
2. On the instance:

   ```bash
   cd ~/infra/redis    && docker compose up -d --force-recreate
   cd ~/infra/postgres && docker compose up -d --force-recreate
   ```

   The `secrets` containers fetch the new values. Redis loads the new user.
   `password-sync` sets the new Postgres password inside the database.
3. Update the apps that connect with the old values.

**Postgres username or database name** changes are the exception: Postgres
creates them only on the very first start. Before you have real data, wipe
and start again with `docker compose down -v && docker compose up -d`
(**deletes all data**). With real data, create the new user and database in
`psql` instead.

---

## Sizing

Everything is sized for a **small project on one t3.medium (4 GB RAM)**:

| Service            | Memory cap | Main settings |
|--------------------|-----------:|---------------|
| Kafka              | 1 GB       | 512 MB heap, 2 network + 2 I/O threads, 16 MB log-cleaner buffer |
| Redis              | 256 MB     | `maxmemory 128mb` |
| PostgreSQL         | 512 MB     | `shared_buffers=128MB`, `max_connections=30` |
| **Services total** | **~1.8 GB** | the run-once containers exit after a few seconds |
| OS + Docker        | ~0.5 GB    | |
| Your consumer app + file cache | ~1.7 GB | |

Plus a 2 GB swap file (Step 3) as a safety net. Check real use any time with:

```bash
docker stats --no-stream      # memory used vs. limit per container
free -h                       # whole machine, including swap
```

If a container shows memory close to its limit, or `free -h` shows swap
steadily in use, move to **t3.large (8 GB)** and roughly double the numbers:

| Setting | 4 GB (now) | 8 GB |
|---------|-----------|------|
| `KAFKA_HEAP_OPTS` in kafka/kafka.env | `-Xms512m -Xmx512m` | `-Xms1g -Xmx1g` |
| `mem_limit` in kafka/docker-compose.yml | `1g` | `2g` |
| `maxmemory` in redis/redis.conf | `128mb` | `512mb` |
| `mem_limit` in redis/docker-compose.yml | `256m` | `768m` |
| `shared_buffers` / `effective_cache_size` / `max_connections` in postgres/docker-compose.yml | `128MB` / `512MB` / `30` | `256MB` / `1GB` / `100` |
| `mem_limit` in postgres/docker-compose.yml | `512m` | `1g` |

After changing, run `docker compose up -d --force-recreate` in that folder.

**Disk:** Kafka keeps messages 7 days or 256 MB per partition, whichever
comes first. One 10-partition topic uses at most about 2.5 GB, so 30 GB is
plenty for a few topics plus Redis and Postgres data.

---

## Troubleshooting

When `docker compose up` fails, first read the log of the container it names:
`docker compose logs secrets`, `docker compose logs kafka-init` or
`docker compose logs password-sync`.

| Symptom | Fix |
|---------|-----|
| `permission denied ... docker.sock` | You skipped logging out after `usermod`. SSH out and back in. |
| `docker: 'compose' is not a docker command` | Redo the Compose plugin step in Step 3. |
| `service "secrets" didn't complete successfully` | Read `docker compose logs secrets`; the message says which of the rows below applies. |
| `could not get AWS credentials from the instance's IAM role` | No IAM role attached to the instance. Redo Step 6, part 3. |
| `refused the request (400): ... AccessDeniedException` | The role's policy doesn't allow `infra/secrets`. Check `<ACCOUNT_ID>` and the name in the policy (Step 6). |
| `refused the request (400): ... ResourceNotFoundException` | No secret named `infra/secrets` in ap-south-1. Check the name and region (Step 5). |
| `... must be ...` / `... is still CHANGE_ME` / `has no "redis" section` | The secret's JSON breaks the rules in Step 5. Edit the secret and run `docker compose up -d` again. |
| A container keeps restarting, `docker inspect <name> \| grep OOMKilled` shows `true`, or Kafka logs `OutOfMemoryError` | It hit its memory cap. Raise that service's numbers (see Sizing), moving to t3.large if needed. |
| Kafka `AccessDeniedException /var/lib/kafka/data` | In `kafka/`: `docker compose down -v` (deletes data), then `docker compose up -d`. |
| Kafka `Invalid cluster.id` | `CLUSTER_ID` changed after the first start. Put the old value back, or wipe with `docker compose down -v`. |
| Kafka `UNKNOWN_TOPIC_OR_PARTITION` | Auto-create is off. Add the topic to `TOPICS` and run `docker compose up -d`. |
| Redis `OOM command not allowed` | Redis hit `maxmemory`. Raise it (and `mem_limit`), or switch to `allkeys-lru` if it's a cache. |
| Redis `NOAUTH` / `WRONGPASS` | The app must send **both** username and password from the secret. After editing the secret, run `docker compose up -d --force-recreate` in `redis/`. |
| Postgres `password authentication failed` | The app uses an old password. After editing the secret, run `docker compose up -d --force-recreate` in `postgres/`, then check `docker compose logs password-sync`. |
| Postgres `too many clients` | Raise `max_connections` in postgres/docker-compose.yml, or use a connection pool in the app. |
| App gets `Connection refused localhost:...` from a container | Add `network_mode: host` to that app's service (Step 14). |
