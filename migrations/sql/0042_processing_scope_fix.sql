-- =============================================================================
-- 0042 Who sees which processing files (decided 22 Dec 2026).
-- A Sales Manager whose second role was Partnerships Manager saw every file,
-- because Partnerships Manager had "all" on the Processing menus and two roles
-- give the wider scope.
-- * Partnerships Manager: own files only; the code adds every file that came
--   from a partner for anyone who can view Partner Clients.
-- * Sales Manager: "team" becomes the reporting line ("subtree": everyone who
--   reports to them, directly or not), on every Processing menu.
-- Only these two roles change; scopes changed by hand to something else stay.
-- =============================================================================

UPDATE role_menu_permissions p
   SET data_scope = 'own'
  FROM roles r
 WHERE r.id = p.role_id
   AND r.key = 'partnerships_manager'
   AND p.menu_key IN ('processing.files', 'processing.board', 'processing.renewals')
   AND p.data_scope = 'all';

UPDATE role_menu_permissions p
   SET data_scope = 'subtree'
  FROM roles r
 WHERE r.id = p.role_id
   AND r.key = 'sales_manager'
   AND p.menu_key LIKE 'processing.%'
   AND p.data_scope = 'team';
