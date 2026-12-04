CREATE TABLE agentlinkops_handoffs (
  project TEXT NOT NULL,
  packet_id TEXT NOT NULL,
  envelope_hash TEXT NOT NULL,
  binding TEXT NOT NULL,
  PRIMARY KEY (project, packet_id),
  FOREIGN KEY (project, packet_id) REFERENCES packets(project, id)
);
CREATE TABLE agentlinkops_outcome_receipts (
  project TEXT NOT NULL,
  packet_id TEXT NOT NULL,
  request_key TEXT NOT NULL,
  event TEXT NOT NULL,
  PRIMARY KEY (project, request_key),
  FOREIGN KEY (project, packet_id) REFERENCES agentlinkops_handoffs(project, packet_id)
);
