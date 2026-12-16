permit (
  principal is AgentCore::IamEntity,
  action == AgentCore::Action::"live___get_evidence",
  resource == AgentCore::Gateway::"arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-live-klmnopqrst"
)
when {
  (
    principal.id == "arn:aws:sts::111122223333:assumed-role/rl-agent"
    || principal.id like "arn:aws:sts::111122223333:assumed-role/rl-agent/*"
  )
  && context.input has source
  && context.input.source == "live"
  && ["node_disk", "node_kernel", "k8s_workload", "k8s_release", "backup_status"].contains(context.input.profile)
};
