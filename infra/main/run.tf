# Cloud Run: the load generator (with the Managed Prometheus sidecar), Grafana,
# and the simulation sweep job. Nothing here exists until images are built.

locals {
  have_images  = var.image_tag != ""
  app_image    = "${local.ar_path}/cachelab:${var.image_tag}"
  grafana_url  = "https://cachelab-grafana-${data.google_project.this.number}.${var.region}.run.app"
  gmp_image    = "us-docker.pkg.dev/cloud-ops-agents-artifacts/cloud-run-gmp-sidecar/cloud-run-gmp-sidecar:1.2.0"
  run_loadgen  = local.have_images && var.testbed
  secret_names = { for k in local.loadgen_secrets : k => google_secret_manager_secret.loadgen[k].secret_id }
}

# ---------------- Managed Prometheus scrape config ----------------
resource "google_secret_manager_secret" "gmp_config" {
  secret_id = "cachelab-gmp-config"
  replication {
    auto {}
  }
  depends_on = [google_project_service.svc]
}

resource "google_secret_manager_secret_version" "gmp_config" {
  secret      = google_secret_manager_secret.gmp_config.id
  secret_data = file("${path.module}/rungmp.yaml")
}

resource "google_secret_manager_secret_iam_member" "gmp_config" {
  secret_id = google_secret_manager_secret.gmp_config.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.loadgen.email}"
}

# ---------------- Load generator ----------------
resource "google_cloud_run_v2_service" "loadgen" {
  count               = local.run_loadgen ? 1 : 0
  name                = "cachelab-loadgen"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account                  = google_service_account.loadgen.email
    timeout                          = "3600s"
    max_instance_request_concurrency = 40
    # One instance holds the run state; it must keep CPU between requests
    # because runs execute in the background.
    scaling {
      min_instance_count = 1
      max_instance_count = 1
    }
    vpc_access {
      egress = "PRIVATE_RANGES_ONLY"
      network_interfaces {
        network    = google_compute_network.vpc.id
        subnetwork = google_compute_subnetwork.run.id
      }
    }

    containers {
      name    = "app"
      image   = local.app_image
      command = ["cachelab-loadgen"]
      ports {
        container_port = 8080
      }
      resources {
        limits   = { cpu = "2", memory = "2Gi" }
        cpu_idle = false
      }
      env {
        name  = "REDIS_LRU_HOST"
        value = google_redis_instance.cache["lru"].host
      }
      env {
        name  = "REDIS_LFU_HOST"
        value = google_redis_instance.cache["lfu"].host
      }
      env {
        name  = "REDIS_PORT"
        value = tostring(google_redis_instance.cache["lru"].port)
      }
      env {
        name  = "DB_HOST"
        value = google_sql_database_instance.db[0].private_ip_address
      }
      env {
        name  = "DB_NAME"
        value = google_sql_database.app[0].name
      }
      env {
        name  = "DB_USER"
        value = google_sql_user.app[0].name
      }
      env {
        name  = "RESULTS_BUCKET"
        value = google_storage_bucket.results.name
      }
      dynamic "env" {
        for_each = {
          DB_PASSWORD    = "cachelab-db-password"
          REDIS_LRU_AUTH = "cachelab-redis-lru"
          REDIS_LFU_AUTH = "cachelab-redis-lfu"
        }
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = local.secret_names[env.value]
              version = "latest"
            }
          }
        }
      }
      startup_probe {
        http_get {
          path = "/healthz"
        }
        period_seconds    = 5
        failure_threshold = 24
      }
    }

    containers {
      name       = "collector"
      image      = local.gmp_image
      depends_on = ["app"]
      resources {
        limits   = { cpu = "1", memory = "512Mi" }
        cpu_idle = false
      }
      volume_mounts {
        name       = "gmp-config"
        mount_path = "/etc/rungmp"
      }
    }

    volumes {
      name = "gmp-config"
      secret {
        secret = google_secret_manager_secret.gmp_config.secret_id
        items {
          version = "latest"
          path    = "config.yaml"
        }
      }
    }
  }

  depends_on = [
    google_secret_manager_secret_version.loadgen,
    google_secret_manager_secret_iam_member.loadgen,
    google_secret_manager_secret_version.gmp_config,
    google_secret_manager_secret_iam_member.gmp_config,
    google_project_iam_member.sa,
  ]
}

# ---------------- Grafana ----------------
resource "random_password" "grafana" {
  length  = 20
  special = false
}

resource "google_secret_manager_secret" "grafana" {
  secret_id = "cachelab-grafana-admin"
  replication {
    auto {}
  }
  depends_on = [google_project_service.svc]
}

resource "google_secret_manager_secret_version" "grafana" {
  secret      = google_secret_manager_secret.grafana.id
  secret_data = random_password.grafana.result
}

resource "google_secret_manager_secret_iam_member" "grafana" {
  secret_id = google_secret_manager_secret.grafana.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.grafana.email}"
}

resource "google_cloud_run_v2_service" "grafana" {
  count               = local.have_images ? 1 : 0
  name                = "cachelab-grafana"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account = google_service_account.grafana.email
    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }
    containers {
      image = "${local.ar_path}/grafana:${var.image_tag}"
      ports {
        container_port = 3000
      }
      resources {
        limits = { cpu = "1", memory = "512Mi" }
      }
      env {
        name  = "GCP_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GF_SERVER_ROOT_URL"
        value = local.grafana_url
      }
      env {
        name = "GF_SECURITY_ADMIN_PASSWORD"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.grafana.secret_id
            version = "latest"
          }
        }
      }
      startup_probe {
        http_get {
          path = "/api/health"
        }
        period_seconds    = 3
        failure_threshold = 40
      }
    }
  }

  depends_on = [
    google_secret_manager_secret_version.grafana,
    google_secret_manager_secret_iam_member.grafana,
    google_project_iam_member.sa,
  ]
}

# Grafana does its own login; Cloud Run just lets the browser through.
resource "google_cloud_run_v2_service_iam_member" "grafana_public" {
  count    = local.have_images ? 1 : 0
  name     = google_cloud_run_v2_service.grafana[0].name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# ---------------- Simulation sweeps ----------------
resource "google_cloud_run_v2_job" "sim" {
  count               = local.have_images ? 1 : 0
  name                = "cachelab-sim"
  location            = var.region
  deletion_protection = false

  template {
    task_count  = var.sim_tasks
    parallelism = var.sim_tasks
    template {
      service_account = google_service_account.sim.email
      timeout         = "3600s"
      max_retries     = 0
      containers {
        image   = local.app_image
        command = ["python", "-m", "cachelab.sweep"]
        args    = ["--grid", "all", "--out", "gs://${google_storage_bucket.results.name}/sweeps/latest"]
        resources {
          limits = { cpu = "1", memory = "4Gi" }
        }
      }
    }
  }

  depends_on = [google_project_iam_member.sa, google_storage_bucket_iam_member.results_rw]
}
