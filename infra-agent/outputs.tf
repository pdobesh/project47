output "runtime_id" {
  description = "Runtime ID (the name plus ten characters)."
  value       = module.agent_runtime.runtime_id
}

output "runtime_version" {
  description = "Version of the runtime after this apply. When it differs from live_version, a pull request raises live_version (decision T6, step 3)."
  value       = module.agent_runtime.runtime_version
}

output "live_endpoint_arn" {
  value = module.agent_runtime.live_endpoint_arn
}

output "settings" {
  description = "Settings of the runtime from configuration, for the tests."
  value       = module.agent_runtime.settings
}
