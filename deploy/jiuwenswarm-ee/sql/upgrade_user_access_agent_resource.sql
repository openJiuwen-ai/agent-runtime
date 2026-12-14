-- MariaDB / MySQL. Run in the Manager database as the view owner before
-- upgrading the user backend if Manager does not provision the shared views.
-- Keep the projection in sync with manager_server.core.user_console.shared_views.create_views.
CREATE OR REPLACE SQL SECURITY DEFINER VIEW user_access_agent_resource AS
SELECT r.cluster_id, r.resource_id, r.resource_name, r.match_expr, r.enabled, r.expires_at, r.ref_template_id,
       CASE WHEN JSON_TYPE(JSON_EXTRACT(t.data, '$.upload_local_skill')) = 'BOOLEAN'
                 AND JSON_UNQUOTE(JSON_EXTRACT(t.data, '$.upload_local_skill')) = 'true'
            THEN 1 ELSE 0 END AS upload_local_skill,
       CASE WHEN JSON_TYPE(JSON_EXTRACT(t.data, '$.allow_custom_connector')) = 'BOOLEAN'
                 AND JSON_UNQUOTE(JSON_EXTRACT(t.data, '$.allow_custom_connector')) = 'true'
            THEN 1 ELSE 0 END AS allow_custom_connector,
       CASE WHEN JSON_TYPE(JSON_EXTRACT(t.data, '$.allow_skill_publish')) = 'BOOLEAN'
                 AND JSON_UNQUOTE(JSON_EXTRACT(t.data, '$.allow_skill_publish')) = 'true'
            THEN 1 ELSE 0 END AS allow_skill_publish
FROM instance_agent_resource r
LEFT JOIN agent_template t ON t.template_id = r.ref_template_id;

SELECT upload_local_skill, allow_skill_publish FROM user_access_agent_resource LIMIT 0;
