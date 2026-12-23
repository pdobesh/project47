# Non-secret inputs of the pipeline and of a local plan (decision T1). A pull request changes them.
#
# platform_version is the owner's choice, V1 or V2 (PLAN.md, section 4): V1, chosen on 2026-12-17. It
# stays explicit, never the service default (risk 23). Moving to V2 is a pull request that changes it.
platform_version = "V1"

# live_version is the runtime version the endpoint live serves. The first apply creates version 1.
live_version = "3"
