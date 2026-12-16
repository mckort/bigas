--- a/bigas/resources/product/endpoints.py
+++ b/bigas/resources/product/endpoints.py
@@ -274,7 +274,7 @@
     under needs_mark_released.
 
     Request JSON:
-      { "project_key": "MYL", "fix_version": "0.12.0", "target_ref": "main", "deploy": true }
+      { "project_key": "BIG", "fix_version": "0.12.0", "target_ref": "main", "deploy": true }
     """
     data = request.json or {}
     is_valid, error_msg = validate_request_data(
@@ -316,7 +316,7 @@
     Deploy of main alone does not close a board cut.
 
     Request JSON:
-      { "project_key": "MYL", "fix_version": "0.12.0", "target_ref": "main" }
+      { "project_key": "BIG", "fix_version": "0.12.0", "target_ref": "main" }
     """
     data = request.json or {}
     is_valid, error_msg = validate_request_data(
@@ -1724,7 +1724,7 @@
                     "type": "object",
                     "properties": {
                         "project_key": {
                             "type": "string",
-                            "description": "Portfolio project key (VFA, WAYW, BIG, REM, GPWW, GPW-PROD, FYDA, MYL, FRI, AURA, POF).",
+                            "description": "Portfolio project key (e.g. BIG).",
                         },
                         "fix_version": {
                             "type": "string",
@@ -1753,7 +1753,7 @@
                     "type": "object",
                     "properties": {
                         "project_key": {
                             "type": "string",
-                            "description": "Portfolio project key (VFA, WAYW, BIG, REM, GPWW, GPW-PROD, FYDA, MYL, FRI, AURA, POF).",
+                            "description": "Portfolio project key (e.g. BIG).",
                         },
                         "fix_version": {
                             "type": "string",
