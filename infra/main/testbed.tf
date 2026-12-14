# The billable part. `terraform apply -var testbed=false` tears it down and
# leaves the project, images, results and dashboards in place.

locals {
  # Same instance size, same load; only the eviction policy differs.
  redis_policies = var.testbed ? {
    lru = "allkeys-lru"
    lfu = "allkeys-lfu"
  } : {}
}

resource "google_redis_instance" "cache" {
  for_each           = local.redis_policies
  name               = "cache-${each.key}"
  tier               = "BASIC"
  memory_size_gb     = var.redis_memory_gb
  region             = var.region
  redis_version      = "REDIS_7_2"
  authorized_network = google_compute_network.vpc.id
  connect_mode       = "PRIVATE_SERVICE_ACCESS"
  auth_enabled       = true
  redis_configs = merge(
    {
      "maxmemory-policy" = each.value
      "maxmemory-gb"     = tostring(var.redis_maxmemory_gb)
    },
    each.key == "lfu" && var.redis_lfu_decay_minutes != null ? { "lfu-decay-time" = tostring(var.redis_lfu_decay_minutes) } : {},
  )
  labels     = { policy = each.key }
  depends_on = [google_service_networking_connection.psa]
}

resource "random_password" "db" {
  length  = 24
  special = false
}

resource "google_sql_database_instance" "db" {
  count               = var.testbed ? 1 : 0
  name                = "cachelab-db"
  region              = var.region
  database_version    = "POSTGRES_16"
  deletion_protection = false

  settings {
    tier              = var.db_tier
    edition           = "ENTERPRISE"
    availability_type = "ZONAL"
    disk_type         = "PD_SSD"
    disk_size         = 20
    ip_configuration {
      ipv4_enabled    = false
      private_network = google_compute_network.vpc.id
    }
    insights_config {
      query_insights_enabled = true
    }
    database_flags {
      name  = "max_connections"
      value = "200"
    }
  }
  depends_on = [google_service_networking_connection.psa]
}

resource "google_sql_database" "app" {
  count    = var.testbed ? 1 : 0
  name     = "cachelab"
  instance = google_sql_database_instance.db[0].name
}

resource "google_sql_user" "app" {
  count    = var.testbed ? 1 : 0
  name     = "cachelab"
  instance = google_sql_database_instance.db[0].name
  password = random_password.db.result
}

# ---------------- Secrets for the load generator ----------------
# Keyed by name only: for_each must not see the (sensitive) values.
locals {
  loadgen_secrets = var.testbed ? toset(["cachelab-db-password", "cachelab-redis-lru", "cachelab-redis-lfu"]) : toset([])
}

resource "google_secret_manager_secret" "loadgen" {
  for_each  = local.loadgen_secrets
  secret_id = each.key
  replication {
    auto {}
  }
  depends_on = [google_project_service.svc]
}

resource "google_secret_manager_secret_version" "loadgen" {
  for_each = local.loadgen_secrets
  secret   = google_secret_manager_secret.loadgen[each.key].id
  secret_data = {
    "cachelab-db-password" = random_password.db.result
    "cachelab-redis-lru"   = google_redis_instance.cache["lru"].auth_string
    "cachelab-redis-lfu"   = google_redis_instance.cache["lfu"].auth_string
  }[each.key]
}

resource "google_secret_manager_secret_iam_member" "loadgen" {
  for_each  = local.loadgen_secrets
  secret_id = google_secret_manager_secret.loadgen[each.key].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.loadgen.email}"
}
