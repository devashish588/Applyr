import { CloudOff } from "lucide-react"
import { Button } from "./button"
import { EmptyState } from "./empty-state"

/** The data couldn't be fetched, which is not the same as having none. */
export function LoadError({ what, onRetry }: { what: string; onRetry: () => void }) {
  return (
    <EmptyState
      compact
      icon={CloudOff}
      title={`Couldn't load ${what}`}
      description="The server didn't answer properly. This is usually temporary."
      action={<Button variant="secondary" size="sm" onClick={onRetry}>Try again</Button>}
    />
  )
}
