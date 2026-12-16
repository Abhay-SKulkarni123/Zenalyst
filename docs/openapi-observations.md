# OpenAPI Observations (no changes made to `openapi.yaml`)

`openapi.yaml` was treated as immutable per assignment. Observations for a future revision:

1. **Join response includes `left_non_empty_rows` / `right_non_empty_rows` but not matched counts.** The response is sufficient, but adding matched-left/matched-right counts would make debugging match-rate decisions easier without recomputation.
2. **Error schema is generic (`Problem`) while some endpoints include extra fields (e.g. approval conflict `result`).** Documenting extension members explicitly would improve client typing.
3. **`GET /rows` omits `total_count` while pagination is cursor-based.** This is fine for cursor pagination; documenting it as intentional avoids client assumptions.
4. **Build/job states are strings with implicit lifecycle.** An explicit enum (`queued|running|succeeded|failed`) and transition notes would reduce ambiguity.
5. **No explicit max `limit` for pagination endpoints.** A documented cap would protect service behavior (server currently accepts validated input; tests use small limits).
6. **Bonus endpoints (`activate`/`rollback`) are present in spec but were not implemented in core stage.** Keep as-is for assignment; implementation should clarify idempotency/conflict semantics in text.
7. **`source_row`/row numbering semantics are implied.** Explicitly stating it is 1-based and stable per source file would help implementers.
