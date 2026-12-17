# Non-secret inputs of the pipeline and of a local plan (decision T1). A pull request changes them.
#
# platform_version is the owner's choice, V1 or V2 (PLAN.md, section 4). It stays unset until then, so
# a plan fails instead of taking the service default (risk 23).
#
# live_version is the runtime version the endpoint live serves. The first apply creates version 1.
live_version = "1"
