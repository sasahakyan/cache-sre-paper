variable "project_id" {
  type    = string
  default = "cache-sre-paper"
}

variable "org_id" {
  type        = string
  description = "Numeric organization ID the project is created under."
}

variable "billing_account" {
  type        = string
  description = "Billing account ID, e.g. 0123AB-456789-CDEF01."
}

variable "region" {
  type    = string
  default = "europe-west1"
}

variable "budget_usd" {
  type    = number
  default = 30
}
