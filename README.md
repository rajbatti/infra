# infra

Kafka, Redis and PostgreSQL in Docker on **one EC2 instance**. Each one
listens only on the instance's localhost, so programs on the same machine can
connect but nothing on the internet can.

| Service    | Address from apps on the instance | Folder      |
|------------|-----------------------------------|-------------|
| Kafka      | `localhost:9092`                  | `kafka/`    |
| Redis      | `localhost:6379` (username/password) | `redis/`    |
| PostgreSQL | `localhost:5432` (username/password) | `postgres/` |

All usernames and passwords live in **one AWS Secrets Manager secret named
`infra/secrets`**. The repo holds just a sample of its contents,
`secrets.example.json`.

```
infra/
├── kafka/
│   ├── docker-compose.yml   # container, 1 GB memory limit, health check, log rotation
│   ├── kafka.env            # every Kafka setting in one file
│   └── create-topic.sh      # ./create-topic.sh ws-events 10
├── redis/
│   ├── docker-compose.yml   # container, 256 MB memory limit, health check, log rotation
│   ├── redis.conf           # memory, persistence, bind to 127.0.0.1
│   └── cli.sh               # redis-cli, already logged in
├── postgres/
│   ├── docker-compose.yml   # container, settings, 512 MB memory limit, health check
│   └── psql.sh              # psql, already logged in
├── aws/
│   └── ec2-read-secret-policy.json  # IAM policy: EC2 may read infra/secrets only
├── secrets.example.json     # SAMPLE of the secret's JSON (committed)
├── make-secrets.sh          # secret -> redis/.env, redis/users.acl, postgres/.env
├── .gitignore               # keeps real secrets and generated files out of git
└── README.md
```

Not in git (created on the server by `make-secrets.sh`): `redis/.env`,
`redis/users.acl`, `postgres/.env`, and `secrets.json` if you use the local-file
option.

---

## Part A: Prepare the EC2 instance (once)

### Step 1: Launch the instance

In the AWS console go to **EC2 → Launch instance** and choose:

| Setting        | Value                                                      |
|----------------|------------------------------------------------------------|
| AMI            | **Amazon Linux 2023** (64-bit x86 or Arm)                  |
| Instance type  | **t3.medium** (2 vCPU, 4 GB). All three fit; see Sizing |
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
sudo snap install aws-cli --classic           # AWS CLI (Amazon Linux already has it)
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

### Step 5: Store the usernames and passwords in AWS Secrets Manager (first time only)

The secret is one JSON value named **`infra/secrets`**, in the same region as
the instance: **`ap-south-1` (Mumbai)**. Its contents have the same shape as `secrets.example.json`:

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

Rules (`make-secrets.sh` stops with a clear message if one is broken):

- **usernames / database**: lowercase letters, digits and `_`, starting with a letter or `_`.
- **passwords**: 16 to 128 characters, only `A-Z a-z 0-9 . _ ~ -` (so they
  work in connection URLs without escaping). `openssl rand -hex 24` makes a good one.

Cost: about **$0.40 per month** for the one secret.

#### 5a. Create the secret

**In the AWS console:**

1. Open **Secrets Manager → Store a new secret**.
2. Secret type: **Other type of secret**. Click the **Plaintext** tab.
3. Paste the JSON above with your names and two real passwords
   (run `openssl rand -hex 24` twice to make them).
4. Encryption key: leave `aws/secretsmanager`. Click **Next**.
5. Secret name: **`infra/secrets`**. Click **Next**, leave rotation off,
   **Next**, then **Store**.

**Or with the AWS CLI on your laptop** (in the `infra` folder). The script
fills in random passwords for you, then you upload and delete the local copies:

```bash
cp secrets.example.json secrets.json
nano secrets.json                     # change the names if you like; leave CHANGE_ME
./make-secrets.sh                     # replaces CHANGE_ME with random passwords
aws secretsmanager create-secret --region ap-south-1 \
  --name infra/secrets --secret-string file://secrets.json
rm secrets.json redis/.env redis/users.acl postgres/.env
```

#### 5b. Let the instance read the secret (IAM role)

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

#### 5c. Fetch the secret on the instance

```bash
cd ~/infra
./make-secrets.sh --aws
```

Output:

```
Reading secret "infra/secrets" from AWS Secrets Manager (ap-south-1)
Wrote redis/.env
Wrote redis/users.acl
Wrote postgres/.env
```

The region is detected from the instance. Run
`./make-secrets.sh --aws <other-name>` for a secret with a different name.

What the script writes:

| File               | Used by    | Contains |
|--------------------|------------|----------|
| `redis/.env`       | Redis container | `REDIS_USERNAME`, `REDIS_PASSWORD` |
| `redis/users.acl`  | Redis server    | the Redis user, with the password stored only as a SHA-256 hash. The nameless `default` user is switched off |
| `postgres/.env`    | Postgres container | `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` |

**To see the passwords later**, open the secret in the console and click
**Retrieve secret value**, or run on the instance:

```bash
aws secretsmanager get-secret-value --secret-id infra/secrets \
  --query SecretString --output text --region ap-south-1
```

#### Without AWS Secrets Manager (local file)

Skip 5a to 5c and keep the values in a file on the server instead:

```bash
cd ~/infra
cp secrets.example.json secrets.json
nano secrets.json        # leave CHANGE_ME to get random passwords
./make-secrets.sh        # no --aws: reads secrets.json
```

`secrets.json` is readable only by you and is in `.gitignore`. Back it up
yourself: if the instance is lost, so are the passwords.

Changing them later is covered in **Change a username or password** below.

---

## Part B: Kafka

### Step 6: Set a unique cluster ID (first time only)

```bash
cd ~/infra/kafka
chmod +x create-topic.sh
docker run --rm apache/kafka:4.0.0 /opt/kafka/bin/kafka-storage.sh random-uuid
```

It prints something like `q1Sh-9_ISia_zwGINzRvyQ`. Paste it into `kafka.env`:

```bash
nano kafka.env        # set CLUSTER_ID=<the value printed above>
```

Do not change `CLUSTER_ID` after Kafka has started once, because the stored
data is tied to it.

### Step 7: Start Kafka

```bash
docker compose up -d
docker compose ps        # wait ~30 s until STATUS shows (healthy)
```

If it doesn't become healthy: `docker compose logs -f kafka`.

### Step 8: Create your topic

```bash
./create-topic.sh ws-events 10          # topic "ws-events", 10 partitions, 7-day retention
./create-topic.sh ws-events 10 24       # same, but keep messages 24 hours
```

### Step 9: Test Kafka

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

---

## Part C: Redis

### Step 10: Start Redis

```bash
cd ~/infra/redis
docker compose up -d
docker compose ps             # wait until STATUS shows (healthy)
```

### Step 11: Test Redis

`./cli.sh` runs `redis-cli` logged in as your user from the secret:

```bash
./cli.sh ping                 # PONG
./cli.sh set hello world      # OK
./cli.sh get hello            # "world"
./cli.sh                      # interactive shell (type "exit" to leave)
```

Check that logging in **without** a username is refused:

```bash
docker exec redis redis-cli -h 127.0.0.1 ping      # NOAUTH Authentication required
```

Redis settings live in `redis/redis.conf`: 128 MB memory cap, data saved to
disk every second, localhost only. With `maxmemory-policy noeviction`, writes
fail with an error when Redis is full instead of keys being silently
deleted. If you only use Redis as a cache, change it to `allkeys-lru`.

---

## Part D: PostgreSQL

### Step 12: Start PostgreSQL

```bash
cd ~/infra/postgres
docker compose up -d
docker compose ps             # wait until STATUS shows (healthy)
```

On this first start Postgres creates the user, password and database from
the secret (Step 5).

### Step 13: Test PostgreSQL

`./psql.sh` runs `psql` logged in as your user and database from the secret:

```bash
./psql.sh
```

At the `app=#` prompt:

```sql
CREATE TABLE test (id serial PRIMARY KEY, msg text);
INSERT INTO test (msg) VALUES ('hello postgres');
SELECT * FROM test;
\q
```

---

## Part E: Check everything and connect your apps

### Step 14: Confirm all three are healthy and private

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

### Step 15: Connection settings for your apps

Programs **running on the same EC2 instance** use the names and passwords
from the secret (shown here with the sample names):

```
Kafka     bootstrap.servers = localhost:9092
Redis     redis://app_redis:<redis password>@localhost:6379/0
Postgres  postgresql://app_pg:<postgres password>@localhost:5432/app
```

Python example (`pip install confluent-kafka redis psycopg[binary]`):

```python
from confluent_kafka import Producer
import redis, psycopg

Producer({"bootstrap.servers": "localhost:9092"}).produce("ws-events", b"hello")
r = redis.Redis(host="localhost", port=6379, username="app_redis", password="<redis password>")
r.set("k", "v")
with psycopg.connect("postgresql://app_pg:<postgres password>@localhost:5432/app") as conn:
    print(conn.execute("SELECT 1").fetchone())
```

If the app **runs in its own Docker container** on the same instance, add
`network_mode: host` to that service in its `docker-compose.yml`. Without
it, `localhost` inside the container means the container itself, not the EC2
host:

```yaml
services:
  consumer:
    build: .
    network_mode: host
    env_file: .env      # KAFKA_BOOTSTRAP=localhost:9092, REDIS_URL=..., DATABASE_URL=...
```

### Step 16 (optional): Use them from your laptop

Use an SSH tunnel. The ports stay closed in the security group:

```bash
ssh -i my-key.pem -N \
  -L 9092:localhost:9092 \
  -L 6379:localhost:6379 \
  -L 5432:localhost:5432 \
  ec2-user@<EC2_PUBLIC_IP>
```

While that runs, tools on your laptop (DBeaver, RedisInsight, etc.) can
connect to `localhost` on those ports.

---

## Day-to-day commands

Run each set inside that service's folder (`~/infra/kafka`, `~/infra/redis`, `~/infra/postgres`).

**Any service**

| Task                         | Command |
|------------------------------|---------|
| Status / health              | `docker compose ps` |
| Live logs                    | `docker compose logs -f` |
| Stop (data kept)             | `docker compose down` |
| Start                        | `docker compose up -d` |
| Restart                      | `docker compose restart` |
| Apply config changes         | `docker compose up -d --force-recreate` |
| Memory / CPU of all three    | `docker stats` |
| Disk used by data volumes    | `docker system df -v` |
| **Wipe all data** (careful)  | `docker compose down -v` |

**Kafka**

| Task                         | Command |
|------------------------------|---------|
| List topics                  | `docker exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list` |
| Describe a topic             | `docker exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --describe --topic ws-events` |
| Add partitions (can't reduce)| `docker exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --alter --topic ws-events --partitions 20` |
| Consumer group lag           | `docker exec kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --all-groups` |
| Delete a topic               | `docker exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --delete --topic ws-events` |

**Redis**

| Task                         | Command |
|------------------------------|---------|
| Open a shell                 | `./cli.sh` |
| Memory use                   | `./cli.sh info memory \| grep human` |
| Number of keys               | `./cli.sh dbsize` |
| List users                   | `./cli.sh acl list` |
| Back up (snapshot to host)   | `./cli.sh save && docker cp redis:/data/dump.rdb ./redis-$(date +%F).rdb` |

**PostgreSQL**

| Task                         | Command |
|------------------------------|---------|
| Open psql                    | `./psql.sh` |
| List databases / tables      | `\l` and `\dt` inside psql |
| Back up                      | `docker exec postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > db-$(date +%F).dump` |
| Restore                      | `docker exec -i postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean' < db-2026-12-03.dump` |
| Active connections           | `./psql.sh -c "SELECT count(*) FROM pg_stat_activity;"` |

**After a reboot** all three start on their own: Docker is enabled at boot
and every container has `restart: unless-stopped`. Check with
`docker ps`.

Copy backups off the instance (e.g. `aws s3 cp db-2026-12-03.dump s3://<bucket>/`).
A backup that exists only on the same EBS volume is lost with it.

### Change a username or password

First update the values at the source:

- **AWS secret**: console → Secrets Manager → `infra/secrets` →
  **Retrieve secret value → Edit**, save. Then on the instance:
  `cd ~/infra && ./make-secrets.sh --aws`.
- **Local file**: edit `secrets.json`, then run `./make-secrets.sh`.

Then:

**Redis** (username or password): recreate Redis so it loads the new user file.

```bash
cd ~/infra/redis && docker compose up -d --force-recreate
```

**Postgres password**: Postgres reads `.env` only when the database is first
created, so also change the password inside the database:

```bash
cd ~/infra/postgres
docker compose up -d --force-recreate      # container picks up the new .env
./psql.sh -c "ALTER USER \"$(grep ^POSTGRES_USER= .env | cut -d= -f2)\" PASSWORD '$(grep ^POSTGRES_PASSWORD= .env | cut -d= -f2)';"
```

**Postgres username or database name**: easiest before you have real data.
Wipe and start again with `docker compose down -v && docker compose up -d`
(**deletes all data**). With real data, create the new user and database in
`psql` instead.

Then update the apps that connect with the old values.

---

## Sizing

Everything is sized for a **small project on one t3.medium (4 GB RAM)**:

| Service            | Memory cap | Main settings |
|--------------------|-----------:|---------------|
| Kafka              | 1 GB       | 512 MB heap, 2 network + 2 I/O threads, 16 MB log-cleaner buffer |
| Redis              | 256 MB     | `maxmemory 128mb` |
| PostgreSQL         | 512 MB     | `shared_buffers=128MB`, `max_connections=30` |
| **Services total** | **~1.8 GB** | |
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

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `permission denied ... docker.sock` | You skipped logging out after `usermod`. SSH out and back in. |
| `docker: 'compose' is not a docker command` | Redo the Compose plugin step in Step 3. |
| `Run ../make-secrets.sh first` | You skipped Step 5. Run `~/infra/make-secrets.sh --aws`. |
| `env file .../postgres/.env not found` | You skipped Step 5. Run `~/infra/make-secrets.sh --aws`. |
| `... must be ...` / `... is still CHANGE_ME` | A name or password in the secret breaks the rules in Step 5. Fix the secret and run again. |
| `AccessDeniedException` from `make-secrets.sh --aws` | The instance has no IAM role, or the policy's region/account/name is wrong. Redo Step 5b. |
| `ResourceNotFoundException` | No secret named `infra/secrets` in that region. Check the name and that it's in the instance's region. |
| `Unable to locate credentials` | No IAM role attached to the instance (Step 5b, part 3). |
| Redis exits, log says `users.acl ... Is a directory` | Redis started before Step 5. In `redis/`: `docker compose down`, `rm -rf users.acl`, run `../make-secrets.sh`, then `docker compose up -d`. |
| A container keeps restarting, `docker inspect <name> \| grep OOMKilled` shows `true`, or Kafka logs `OutOfMemoryError` | It hit its memory cap. Raise that service's numbers (see Sizing), moving to t3.large if needed. |
| Kafka `AccessDeniedException /var/lib/kafka/data` | In `kafka/`: `docker compose down -v` (deletes data), then `docker compose up -d`. |
| Kafka `Invalid cluster.id` | `CLUSTER_ID` changed after the first start. Put the old value back, or wipe with `docker compose down -v`. |
| Kafka `UNKNOWN_TOPIC_OR_PARTITION` | Auto-create is off. Create the topic with `./create-topic.sh`. |
| Redis `OOM command not allowed` | Redis hit `maxmemory`. Raise it (and `mem_limit`), or switch to `allkeys-lru` if it's a cache. |
| Redis `NOAUTH` / `WRONGPASS` | The app must send **both** username and password from the secret. After editing secrets, recreate Redis (see **Change a username or password**). |
| Postgres `password authentication failed` | The password in the secret was changed after the first start. Follow **Change a username or password**. |
| Postgres `too many clients` | Raise `max_connections` in postgres/docker-compose.yml, or use a connection pool in the app. |
| App gets `Connection refused localhost:...` from a container | Add `network_mode: host` to that app's service (Step 15). |
