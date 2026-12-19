-- 只统计时间窗口内按岗位 ID 去重的数量，不读取聊天正文。
SELECT COUNT(DISTINCT job_id) AS jobs
FROM jobs
WHERE url LIKE 'https://www.zhipin.com/%'
  AND date(created_at,'+8 hours') BETWEEN '2026-10-28' AND '2026-11-18';
