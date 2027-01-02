import type { BoardColumn } from "@/api/applications"
import { Button, Modal } from "@/components/ui"
import { endings } from "@/lib/application-stages"

/** "How did it end?": closing always says why. */
export function EndDialog({ from, what, onPick, onClose }: { from: BoardColumn | null; what: string; onPick: (outcome: string) => void; onClose: () => void }) {
  return (
    <Modal open={!!from} onClose={onClose} title="How did it end?" size="sm">
      {from && (
        <div className="space-y-2">
          <p className="text-[13px] text-text-secondary">{what} moves to Closed. You can move it back later.</p>
          {endings(from).map((o) => <Button key={o.value} variant="secondary" className="w-full justify-start" onClick={() => onPick(o.value)}>{o.label}</Button>)}
        </div>
      )}
    </Modal>
  )
}
