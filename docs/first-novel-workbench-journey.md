# First novel workbench journey

This guide follows the supported file-project flow from creation through the first cross-volume plan. The Opening Graph writes prose only as a pending candidate; a person must review and confirm each chapter before it becomes official prose or Canon state.

## Start locally

From the repository root, start the API:

```powershell
uv run uvicorn apps.api.main:app --host 127.0.0.1 --port 8000 --reload
```

In a second terminal, start the Web workbench:

```powershell
Set-Location apps/web
npm run dev
```

Open <http://127.0.0.1:3000>. The API runs at <http://127.0.0.1:8000>. Use a new synthetic project while validating this workflow. Generation actions use the project's configured runtime; acceptance tests inject fake generators and do not call an external provider.

## Click through the workflow

1. Open **作品 → 新建小说**. Choose **按现有想法试写** to enter the first scene’s goal, obstacle, and outcome. **生成首章候选** uses the normal writing and review workflow and does not need volume outlines. Discarding it leaves chapter count and Canon unchanged. Use **续写已有小说** for an existing manuscript.
2. For a fully planned book, choose **从灵感开书**, select a direction and continue on **开书准备**. **开始准备故事** activates the Opening Graph. Continue until the initial chapter plans are published. The writer can use a published chapter while later chapters in its volume are still unplanned.
3. Open **章节写作**, generate the next candidate, read it and its review, then revise, discard, or explicitly confirm. Confirmation records prose and Canon. Use **以后按此写** to save guidance for future generations; the current chapter rewrite has its own guidance.
4. Once the last published plan is consumed, return to **开书准备** to plan the rest of the volume or the next volume. At a volume boundary, review the confirmed closing chapter, resolved and open threads, and the upcoming volume’s goal and intended payoff. Previously confirmed chapters keep their planning version and receipts. Use the existing ending plan to finish the book.

## Page acceptance evidence

The live API Playwright suite uses isolated projects and a synthetic model to exercise creation, first-chapter trials, formal planning, human confirmation and volume changes. The API tests also edit a trial draft, review the new version and confirm it. The screenshot shows a synthetic review fixture.

![Synthetic candidate review page showing the complete candidate body, writing warning, Canon snapshot and entity preflight](images/first-novel-candidate-review.png)

## Safety and recovery

- Pending, discarded, or failed candidates do not advance the chapter or Canon state.
- Confirmation rechecks candidate authority and writes prose, state, Canon, and the receipt through the existing transaction.
- Opening Graph prose generation stays single-chapter and manually confirmed. Continuous generation and rewriting of accepted Opening prose are not supported by this flow.
- If planning inputs or graph revisions change, return to **开书构建**, resolve the reported conflict, and rebuild or synchronize before generating more prose.
- A failed generation job should be terminal and leave the candidate/project state available for retry; use the job log for its actionable error.

At a true volume boundary, planning the next volume requires all chapters in the current volume to have been confirmed.
