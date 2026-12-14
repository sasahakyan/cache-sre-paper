variable "project_id" {
  type    = string
  default = "cache-sre-paper"
}

variable "region" {
  type    = string
  default = "europe-west1"
}

# The billable experiment environment: two Memorystore instances, Cloud SQL and
# the load generator. Everything else is free or nearly free when idle.
variable "testbed" {
  type    = bool
  default = false
}

# Empty until the images have been built (scripts/build.sh); Cloud Run
# services and jobs are only created once a tag exists.
variable "image_tag" {
  type    = string
  default = ""
}

variable "redis_memory_gb" {
  type    = number
  default = 1
}

# Memorystore lets maxmemory go down to 20% of capacity, which is how the
# cache-size sweep on the real system is done without recreating instances.
variable "redis_maxmemory_gb" {
  type    = number
  default = 1
}

# Redis decrements an LFU counter once per lfu-decay-time minutes of
# inactivity (default 1). null keeps the Memorystore default.
variable "redis_lfu_decay_minutes" {
  type    = number
  default = null
}

variable "db_tier" {
  type    = string
  default = "db-custom-1-3840"
}

variable "sim_tasks" {
  type        = number
  default     = 8
  description = "Parallel tasks of the simulation sweep job."
}
