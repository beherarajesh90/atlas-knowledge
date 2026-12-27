import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState } from "react";
import { api, isRefused } from "../api/client";
import type { Passage, SheetRows } from "../api/types";
import { Button, errorText, Loading } from "../components/ui";
import { TextView, Trouble } from "./TextView";

const AROUND = 10;
const MORE = 40;
const MOST = 500; // the server's limit on either side

/** A spreadsheet passage as rows of a table. A file with no saved rows is shown as its text. */
export function TableView({ passage, marked }: { passage: Passage; marked: boolean }) {
  const [around, setAround] = useState({ before: AROUND, after: AROUND });
  const q = useQuery({
    queryKey: ["viewer-rows", passage.chunk_id, around.before, around.after],
    queryFn: () => api<SheetRows>(`/sources/${passage.chunk_id}/table?before=${around.before}&after=${around.after}`),
    placeholderData: keepPreviousData,
    retry: false,
    gcTime: 0,
  });

  // Once, when the table first appears: put the cited rows in the upper part of the view.
  const first = useRef<HTMLTableRowElement>(null);
  const placed = useRef(false);
  useLayoutEffect(() => {
    const row = first.current;
    const box = row?.closest(".viewer-table");
    if (!row || !box || placed.current || !marked) return;
    placed.current = true;
    box.scrollTop += row.getBoundingClientRect().top - box.getBoundingClientRect().top - box.clientHeight / 4;
  });

  // Refused means there are no saved rows, or access ended, which the text view will say.
  if (q.isError && isRefused(q.error)) return <TextView passage={passage} marked={marked} />;
  if (q.isError) {
    return (
      <>
        <Trouble onRetry={() => void q.refetch()}>The table couldn't be loaded ({errorText(q.error)}). Here is the text.</Trouble>
        <TextView passage={passage} marked={marked} />
      </>
    );
  }
  if (!q.data) return <Loading label="Opening the table" />;
  const { sheet, columns, rows, more_before, more_after } = q.data;
  const cited = rows.find((r) => r.cited)?.number;
  return (
    <div>
      <h3 className="viewer-where">{sheet}</h3>
      {more_before && around.before < MOST ? (
        <Button variant="ghost" busy={q.isFetching} onClick={() => setAround((a) => ({ ...a, before: Math.min(MOST, a.before + MORE) }))}>
          Show earlier rows
        </Button>
      ) : null}
      <div className="viewer-table" tabIndex={0} role="group" aria-label={`${sheet}, rows ${rows[0]!.number} to ${rows.at(-1)!.number}`}>
        <table>
          <thead>
            <tr>
              <th scope="col">Row</th>
              {columns.map((c, i) => <th key={i} scope="col">{c}</th>)}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.number} ref={r.number === cited ? first : undefined} className={marked && r.cited ? "cited" : undefined}>
                <th scope="row" className="num">
                  {r.number}
                  {marked && r.cited ? <span className="sr-only"> (cited)</span> : null}
                </th>
                {r.cells.map((c, i) => <td key={i}>{c}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {more_after && around.after < MOST ? (
        <Button variant="ghost" busy={q.isFetching} onClick={() => setAround((a) => ({ ...a, after: Math.min(MOST, a.after + MORE) }))}>
          Show later rows
        </Button>
      ) : null}
    </div>
  );
}
