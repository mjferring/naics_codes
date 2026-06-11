<?php
/**
 * Read-only API for the Business Intelligence app.
 * Mirrors the Python server endpoints used by the JS frontend.
 */

header('Content-Type: application/json; charset=utf-8');
header('Access-Control-Allow-Origin: *');

// Database is one level above public_html
$db_path = __DIR__ . '/../data/business_intel.sqlite3';

if (!file_exists($db_path)) {
    http_response_code(503);
    echo json_encode(['error' => 'database_not_found']);
    exit;
}

$db = new SQLite3($db_path, SQLITE3_OPEN_READONLY);
$db->enableExceptions(true);

// Parse the request path (rewritten by .htaccess)
$path = $_SERVER['REQUEST_URI'] ?? '/';
$path = strtok($path, '?'); // strip query string

// ── /api/stats ───────────────────────────────────────────────────────────────
if ($path === '/api/stats') {
    $row = $db->querySingle(
        "SELECT
            COUNT(*) AS companies,
            AVG(quality_score) AS avg_score,
            AVG(marketing_score) AS avg_marketing_score,
            SUM(CASE WHEN website IS NOT NULL THEN 1 ELSE 0 END) AS with_websites,
            SUM(CASE WHEN email IS NOT NULL THEN 1 ELSE 0 END) AS with_emails,
            SUM(CASE WHEN phone IS NOT NULL THEN 1 ELSE 0 END) AS with_phones,
            (SELECT COUNT(*) FROM company_intel) AS intel_items
        FROM companies",
        true
    );
    $grades = query_all($db, "SELECT quality_grade, COUNT(*) AS count FROM companies GROUP BY quality_grade ORDER BY quality_grade");
    $states = query_all($db, "SELECT state, COUNT(*) AS count FROM company_search WHERE state IS NOT NULL GROUP BY state ORDER BY count DESC LIMIT 20");
    echo json_encode(['summary' => $row, 'grades' => $grades, 'states' => $states]);
    exit;
}

// ── /api/companies/<id>/next ──────────────────────────────────────────────────
if (preg_match('#^/api/companies/(\d+)/next$#', $path, $m)) {
    $id = (int)$m[1];
    $cur = $db->querySingle("SELECT marketing_score, quality_score FROM companies WHERE id = $id", true);
    if (!$cur) { http_response_code(404); echo json_encode(['error' => 'not_found']); exit; }
    $ms = (float)$cur['marketing_score'];
    $qs = (float)$cur['quality_score'];
    $stmt = $db->prepare(
        "SELECT id FROM company_search
         WHERE paint_unlikely = 0 AND id != :id
           AND (marketing_score < :ms OR (marketing_score = :ms AND quality_score <= :qs))
         ORDER BY marketing_score DESC, quality_score DESC LIMIT 1"
    );
    $stmt->bindValue(':id', $id, SQLITE3_INTEGER);
    $stmt->bindValue(':ms', $ms, SQLITE3_FLOAT);
    $stmt->bindValue(':qs', $qs, SQLITE3_FLOAT);
    $nxt = $stmt->execute()->fetchArray(SQLITE3_ASSOC);
    if (!$nxt) {
        $nxt = $db->querySingle(
            "SELECT id FROM company_search WHERE paint_unlikely = 0 AND id != $id ORDER BY marketing_score DESC, quality_score DESC LIMIT 1",
            true
        );
    }
    echo json_encode($nxt ? ['id' => (int)$nxt['id']] : ['error' => 'no_next']);
    exit;
}

// ── /api/companies/<id> ───────────────────────────────────────────────────────
if (preg_match('#^/api/companies/(\d+)$#', $path, $m)) {
    $id = (int)$m[1];
    $company = $db->querySingle("SELECT * FROM company_search WHERE id = $id", true);
    if (!$company) { http_response_code(404); echo json_encode(['error' => 'not_found']); exit; }

    $profile   = $db->querySingle("SELECT * FROM company_profiles WHERE company_id = $id", true);
    $executives = query_all($db, "SELECT * FROM executives WHERE company_id = $id ORDER BY slot, observed_at DESC");
    $locations  = query_all($db, "SELECT * FROM locations WHERE company_id = $id ORDER BY confidence DESC");
    $naics      = query_all($db, "SELECT * FROM company_naics WHERE company_id = $id ORDER BY confidence DESC");
    $sic        = query_all($db, "SELECT * FROM company_sic WHERE company_id = $id ORDER BY slot, confidence DESC");
    $expenses   = query_all($db, "SELECT * FROM business_expenses WHERE company_id = $id ORDER BY expense_type");
    $verifications = query_all($db, "SELECT * FROM field_verifications WHERE company_id = $id ORDER BY checked_at DESC, field_name");
    $official_sources = query_all($db, "SELECT * FROM official_field_sources WHERE company_id = $id ORDER BY table_name, field_name");
    $intelligence = query_all($db, "SELECT * FROM company_intel WHERE company_id = $id ORDER BY relevance_score DESC LIMIT 200");
    $observations = query_all($db, "SELECT * FROM observations WHERE company_id = $id ORDER BY observed_at DESC LIMIT 200");
    $spider_runs  = query_all($db, "SELECT * FROM spider_runs WHERE company_id = $id ORDER BY started_at DESC LIMIT 10");
    $ai_runs      = query_all($db, "SELECT * FROM ai_extraction_runs WHERE company_id = $id ORDER BY started_at DESC LIMIT 10");
    $ai_candidates = query_all($db, "SELECT * FROM ai_field_candidates WHERE company_id = $id ORDER BY created_at DESC, confidence DESC LIMIT 200");

    echo json_encode([
        'company'          => $company,
        'profile'          => $profile ?: null,
        'executives'       => $executives,
        'locations'        => $locations,
        'naics'            => $naics,
        'sic'              => $sic,
        'expenses'         => $expenses,
        'verifications'    => $verifications,
        'official_sources' => $official_sources,
        'intelligence'     => $intelligence,
        'observations'     => $observations,
        'spider_runs'      => $spider_runs,
        'ai_runs'          => $ai_runs,
        'ai_candidates'    => $ai_candidates,
    ]);
    exit;
}

// ── /api/companies ────────────────────────────────────────────────────────────
if ($path === '/api/companies') {
    $where  = [];
    $params = [];

    if (!empty($_GET['q'])) {
        $like = '%' . $_GET['q'] . '%';
        $where[] = '(name LIKE :q1 OR website LIKE :q2 OR city LIKE :q3)';
        $params[':q1'] = $params[':q2'] = $params[':q3'] = $like;
    }
    if (!empty($_GET['naics'])) {
        $where[] = 'primary_naics LIKE :naics';
        $params[':naics'] = $_GET['naics'] . '%';
    }
    if (!empty($_GET['state'])) {
        $where[] = 'state = :state';
        $params[':state'] = strtoupper($_GET['state']);
    }
    if (isset($_GET['min_score']) && is_numeric($_GET['min_score'])) {
        $where[] = 'quality_score >= :min_score';
        $params[':min_score'] = (float)$_GET['min_score'];
    }
    if (isset($_GET['min_marketing']) && is_numeric($_GET['min_marketing'])) {
        $where[] = 'marketing_score >= :min_marketing';
        $params[':min_marketing'] = (float)$_GET['min_marketing'];
    }

    $paint = $_GET['paint_unlikely'] ?? '';
    if ($paint === '1') {
        $where[] = 'paint_unlikely = 1';
    } elseif ($paint !== 'all') {
        $where[] = 'paint_unlikely = 0';
    }

    $allowed_sort = [
        'name'            => 'name COLLATE NOCASE',
        'quality_score'   => 'quality_score',
        'marketing_score' => 'marketing_score',
        'state'           => 'state',
        'naics'           => 'primary_naics',
        'updated'         => 'updated_at',
        'employees'       => 'employee_count',
        'revenue'         => 'annual_revenue',
    ];
    $sort_key   = $_GET['sort'] ?? 'quality_score';
    $order_sql  = $allowed_sort[$sort_key] ?? 'quality_score';
    $direction  = (($_GET['dir'] ?? '') === 'asc') ? 'ASC' : 'DESC';
    $limit      = min(max((int)($_GET['limit'] ?? 100), 1), 5000);
    $offset     = max((int)($_GET['offset'] ?? 0), 0);

    $where_sql = $where ? 'WHERE ' . implode(' AND ', $where) : '';
    $sql = "SELECT * FROM company_search $where_sql ORDER BY $order_sql $direction LIMIT :limit OFFSET :offset";
    $params[':limit']  = $limit;
    $params[':offset'] = $offset;

    $rows  = query_all($db, $sql, $params);
    $count_params = array_diff_key($params, [':limit' => 1, ':offset' => 1]);
    $total = (int)(query_all($db, "SELECT COUNT(*) AS c FROM company_search $where_sql", $count_params)[0]['c'] ?? 0);

    echo json_encode(['companies' => $rows, 'total' => $total, 'limit' => $limit, 'offset' => $offset]);
    exit;
}

http_response_code(404);
echo json_encode(['error' => 'not_found']);

// ── Helpers ───────────────────────────────────────────────────────────────────
function query_all(SQLite3 $db, string $sql, array $params = []): array {
    if ($params) {
        $stmt = $db->prepare($sql);
        foreach ($params as $k => $v) {
            $type = is_int($v) ? SQLITE3_INTEGER : (is_float($v) ? SQLITE3_FLOAT : SQLITE3_TEXT);
            $stmt->bindValue($k, $v, $type);
        }
        $result = $stmt->execute();
    } else {
        $result = $db->query($sql);
    }
    $rows = [];
    while ($row = $result->fetchArray(SQLITE3_ASSOC)) {
        $rows[] = $row;
    }
    return $rows;
}
