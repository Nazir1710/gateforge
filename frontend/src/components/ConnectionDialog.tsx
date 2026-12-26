import { useState } from "react";

import { useDashboard } from "../state/context";
import { Dialog } from "./Dialog";
import { Button, Field } from "./ui";

export function ConnectionDialog({ onClose }: { onClose: () => void }) {
  const { keys, setKeys } = useDashboard();
  const [admin, setAdmin] = useState(keys.admin);
  const [proxy, setProxy] = useState(keys.proxy);
  const invalid = (value: string) =>
    value && !/^[\x21-\x7e]+$/.test(value.trim()) ? "A key has no spaces or non-ASCII characters" : null;

  const save = () => {
    if (invalid(admin) || invalid(proxy)) return;
    setKeys({ admin: admin.trim(), proxy: proxy.trim() });
    onClose();
  };

  return (
    <Dialog title="Gateway keys" onClose={onClose}>
      <form
        className="space-y-3"
        onSubmit={(event) => {
          event.preventDefault();
          save();
        }}
      >
        <Field label="Administrator key" error={invalid(admin)}
          hint="Reads statistics and clears caches. Leave empty if you only send requests.">
          <input type="password" autoComplete="off" spellCheck={false} value={admin}
            onChange={(event) => setAdmin(event.target.value)} />
        </Field>
        <Field label="Proxy key" error={invalid(proxy)} hint="Used by the playground and the 429 demonstration.">
          <input type="password" autoComplete="off" spellCheck={false} value={proxy}
            onChange={(event) => setProxy(event.target.value)} />
        </Field>
        <p className="text-xs text-muted">
          Keys are held in this tab's memory only, and reloading forgets them. They are sent to this page's own origin
          and nowhere else. Decline if your browser offers to save them.
        </p>
        <div className="flex flex-wrap justify-end gap-2">
          <Button onClick={() => { setKeys({ admin: "", proxy: "" }); onClose(); }}>Forget keys</Button>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit">Use keys</Button>
        </div>
      </form>
    </Dialog>
  );
}
