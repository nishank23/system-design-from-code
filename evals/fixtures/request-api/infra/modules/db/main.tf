variable "region" { type = string }
variable "tier" { type = string }
variable "max_connections" { type = number }
variable "disk_size_gb" { type = number }

resource "google_sql_database_instance" "main" {
  name             = "orders-db"
  region           = var.region
  database_version = "POSTGRES_16"

  settings {
    tier              = var.tier
    availability_type = "ZONAL"
    disk_type         = "PD_SSD"
    disk_size         = var.disk_size_gb
    disk_autoresize   = false

    database_flags {
      name  = "max_connections"
      value = tostring(var.max_connections)
    }
  }
}

output "connection_name" { value = google_sql_database_instance.main.connection_name }
