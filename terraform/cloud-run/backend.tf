provider "google" {
  project = var.project_id
  region  = var.region
}

terraform {
  required_version = ">= 1.10.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "8.12.0"
    }
  }

  backend "gcs" {}
}
