# ---------------------------------------------------------------------------
# Claims database: MongoDB Atlas free cluster on AWS, in the same region.
# Free clusters can't use PrivateLink/peering, so access is locked to the NAT gateway's IP.
# (Production: an M10+ cluster with PrivateLink.)
# ---------------------------------------------------------------------------
resource "mongodbatlas_project" "main" {
  count  = var.enable_atlas ? 1 : 0
  name   = "${local.name}-run"
  org_id = var.atlas_org_id
}

resource "mongodbatlas_advanced_cluster" "claims" {
  count        = var.enable_atlas ? 1 : 0
  project_id   = mongodbatlas_project.main[0].id
  name         = "${local.name}-claims"
  cluster_type = "REPLICASET"

  replication_specs = [
    {
      region_configs = [
        {
          provider_name         = "TENANT"
          backing_provider_name = "AWS"
          region_name           = var.atlas_region
          priority              = 7
          electable_specs = {
            instance_size = "M0"
          }
        }
      ]
    }
  ]
}

resource "mongodbatlas_project_ip_access_list" "nat" {
  count      = var.enable_atlas ? 1 : 0
  project_id = mongodbatlas_project.main[0].id
  cidr_block = "${aws_eip.nat.public_ip}/32"
  comment    = "AWS NAT gateway of the ${local.name} run VPC"
}

resource "random_password" "mongo" {
  length  = 32
  special = false
}

resource "mongodbatlas_database_user" "app" {
  count              = var.enable_atlas ? 1 : 0
  project_id         = mongodbatlas_project.main[0].id
  username           = "claims_app"
  password           = random_password.mongo.result
  auth_database_name = "admin"

  roles {
    role_name     = "readWrite"
    database_name = "claims"
  }
}

locals {
  # mongodb+srv://<host> -> mongodb+srv://user:pass@<host>/?...
  atlas_srv = var.enable_atlas ? mongodbatlas_advanced_cluster.claims[0].connection_strings.standard_srv : ""
  mongo_uri = var.enable_atlas ? format(
    "mongodb+srv://%s:%s@%s/?retryWrites=true&w=majority&appName=%s",
    mongodbatlas_database_user.app[0].username,
    random_password.mongo.result,
    trimprefix(local.atlas_srv, "mongodb+srv://"),
    local.name,
  ) : ""
}

resource "aws_secretsmanager_secret" "mongo" {
  count                   = var.enable_atlas ? 1 : 0
  name_prefix             = "${local.name}/claims-db-"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "mongo" {
  count     = var.enable_atlas ? 1 : 0
  secret_id = aws_secretsmanager_secret.mongo[0].id
  secret_string = jsonencode({
    uri      = local.mongo_uri
    host     = trimprefix(local.atlas_srv, "mongodb+srv://")
    username = mongodbatlas_database_user.app[0].username
    password = random_password.mongo.result
  })
}
