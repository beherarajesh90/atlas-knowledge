import { useEffect, useRef } from "react";
import { useLocation, useNavigate } from "react-router-dom";

export interface ViewerItem {
  chunkId: string;
  documentId: string;
  title: string;
  n?: number;
}

/** What the viewer is showing. Without a `chunkId` the document was opened from the library. */
export interface ViewerTarget {
  documentId: string;
  title: string;
  chunkId?: string;
  n?: number;
  /** The cited sources of one answer, to step through. */
  group?: ViewerItem[];
}

/** The open document is kept in the history entry, so Back closes it and no URL carries it. The
 * viewer asks the server again every time, so a restored entry grants nothing. */
export function useViewer() {
  const location = useLocation();
  const nav = useNavigate();
  const target = (location.state as { viewer?: ViewerTarget } | null)?.viewer ?? null;
  const here = location.pathname + location.search;
  // Going back takes a moment, and a second Escape or click in it must not go back twice.
  const closing = useRef(false);
  useEffect(() => {
    closing.current = false;
  }, [location]);
  return {
    target,
    open: (next: ViewerTarget) => nav(here, { state: { viewer: next }, replace: target !== null }),
    close: () => {
      if (target === null || closing.current) return;
      closing.current = true;
      nav(-1);
    },
  };
}
