# ---------------------------------------------------------------------------
# ECR repositories for the source simulators (run on ECS Fargate during runs)
# ---------------------------------------------------------------------------
resource "aws_ecr_repository" "generator" {
  for_each             = toset(var.generators)
  name                 = "${var.project}/${each.key}"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "generator" {
  for_each   = aws_ecr_repository.generator
  repository = each.value.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the last 5 images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 5
      }
      action = { type = "expire" }
    }]
  })
}
