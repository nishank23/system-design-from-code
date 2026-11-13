variable "region" { type = string }
variable "image" { type = string }
variable "max_instances" { type = number }
variable "concurrency" { type = number }
variable "db_pool_size" { type = number }
variable "db_connection" { type = string }

resource "google_cloud_run_v2_service" "api" {
  name     = "orders-api"
  location = var.region

  template {
    scaling {
      min_instance_count = 1
      max_instance_count = var.max_instances
    }
    max_instance_request_concurrency = var.concurrency
    timeout                          = "30s"

    containers {
      image = var.image
      resources {
        limits = { cpu = "1", memory = "512Mi" }
      }
      env {
        name  = "DB_POOL_SIZE"
        value = tostring(var.db_pool_size)
      }
    }

    volumes {
      name = "cloudsql"
      cloud_sql_instance { instances = [var.db_connection] }
    }
  }
}

output "uri" { value = google_cloud_run_v2_service.api.uri }
