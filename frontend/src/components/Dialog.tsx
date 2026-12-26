import { useEffect, useId, useRef, type ReactNode } from "react";

/** A modal built on <dialog>, which traps focus and closes on Escape. */
export function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const element = ref.current;
    if (element && !element.open) element.showModal();
  }, []);
  return (
    <dialog ref={ref} onClose={onClose} aria-labelledby={id}>
      <h2 id={id} className="mb-3 text-base font-semibold">{title}</h2>
      {children}
    </dialog>
  );
}
