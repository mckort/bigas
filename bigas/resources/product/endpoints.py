            {
                "name": "create_social_post",
                "description": (
                    "Queue a new X social post on /social-posts (scheduled_at, optional paused status). "
                    "Does not publish; the scheduler posts when due. Outside agents need X (Twitter) on "
                    "Write and project access. Max 280 characters."
                ),
                "path": "/mcp/tools/create_social_post",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Board project key (e.g. BIG, ACME)",
                        },
                        "text": {
                            "type": "string",
                            "description": "Post body (max 280 characters)",
                        },
                        "scheduled_at": {
                            "type": "string",
                            "description": "ISO-8601 UTC when the cron may post",
                        },
                        "status": {
                            "type": "string",
                            "description": "scheduled (default) or paused",
                        },
                        "channel": {
                            "type": "string",
                            "description": "Channel (default x). Outside agents may only use x.",
                        },
                        "account": {
                            "type": "string",
                            "description": (
                                "Optional X handle override (without @). "
                                "Outside agents cannot set this; the project account is used."
                            ),
                        },
                    },
                    "required": ["project_key", "text", "scheduled_at"],
                },
            },
            {
                "name": "schedule_social_post",
                "description": "Alias for create_social_post.",
                "path": "/mcp/tools/schedule_social_post",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {"type": "string"},
                        "text": {"type": "string"},
                        "scheduled_at": {"type": "string"},
                        "status": {"type": "string"},
                        "channel": {"type": "string"},
                        "account": {"type": "string"},
                    },
                    "required": ["project_key", "text", "scheduled_at"],
                },
            },
            {
                "name": "list_social_posts",
                "description": (
                    "List queued social posts from /social-posts (project, channel, status filters). "
                    "Does not publish. Use update_social_post to edit text/schedule or set status "
                    "paused/cancelled. Outside agents only see allowed_projects and channel x "
                    "(optional limit 1–200, default 50). Prefer project_key=ACME "
                    "or BIG when cleaning a catalog."
                ),
                "path": "/mcp/tools/list_social_posts",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "project_key": {
                            "type": "string",
                            "description": "Filter by project key",
                        },
                        "channel": {
                            "type": "string",
                            "description": (
                                "Optional channel filter (owners: default all). "
                                "Outside agents only receive channel x."
                            ),
                        },
                        "status": {
                            "type": "string",
                            "description": (
                                "Filter by status: scheduled, publishing, posted, paused, failed, cancelled"
                            ),
                        },
                        "limit": {
                            "type": "integer",
                            "description": (
                                "Outside agents: max rows to return, from 1 to 200 (default 50). "
                                "Ignored for the owner access key."
                            ),
                        },
                    },
                },
            },
            {
                "name": "update_social_post",
                "description": (
                    "Update text, status, scheduled_at, or channel on an existing /social-posts row. "
                    "Does not publish. Use status=cancelled to drop a queued post, or paused to hold it."
                ),
                "path": "/mcp/tools/update_social_post",
                "method": "POST",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "post_id": {
                            "type": "string",
                            "description": "ID of the post to update",
                        },
                        "text": {
                            "type": "string",
                            "description": "New post body (max 280 characters for X)",
                        },
                        "status": {
                            "type": "string",
                            "description": (
                                "scheduled | publishing | posted | paused | failed | cancelled. "
                                "Outside agents: scheduled, paused, or cancelled only."
                            ),
                        },
                        "scheduled_at": {
                            "type": "string",
                            "description": "New ISO-8601 UTC publish time",
                        },
                        "channel": {
                            "type": "string",
                            "description": "x (only X supported currently)",
                        },
                    },
                    "required": ["post_id"],
                },
            }