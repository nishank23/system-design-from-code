terraform {
  required_providers {
    google = { source = "hashicorp/google", version = "~> 6.0" }
  }
}

provider "google" {
  project = var.project
  region  = var.region
}

module "db" {
  source          = "./modules/db"
  region          = var.region
  tier            = var.db_tier
  max_connections = var.db_max_connections
  disk_size_gb    = var.db_disk_size_gb
}

module "service" {
  source        = "./modules/service"
  region        = var.region
  image         = var.image
  max_instances = var.max_instances
  concurrency   = var.container_concurrency
  db_pool_size  = var.db_pool_size
  db_connection = module.db.connection_name
}

# Shared edge configuration lives in the platform team's repository.
module "edge" {
  source  = "git::https://git.example.com/platform/edge-cdn.git?ref=v3.2.0"
  backend = module.service.uri
}
