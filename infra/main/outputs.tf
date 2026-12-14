output "artifact_registry" {
  value = local.ar_path
}

output "results_bucket" {
  value = google_storage_bucket.results.name
}

output "build_bucket" {
  value = google_storage_bucket.build.name
}

output "build_service_account" {
  value = google_service_account.build.id
}

output "loadgen_url" {
  value = one(google_cloud_run_v2_service.loadgen[*].uri)
}

output "grafana_url" {
  value = one(google_cloud_run_v2_service.grafana[*].uri)
}

output "redis" {
  value = { for k, r in google_redis_instance.cache : k => "${r.host}:${r.port} (${r.redis_configs["maxmemory-policy"]})" }
}

output "db_private_ip" {
  value = one(google_sql_database_instance.db[*].private_ip_address)
}
