import { Link, useLocation } from "react-router-dom"
import { PlainPage } from "@/components/layout/plain-page"
import { buttonVariants } from "@/components/ui/button"

export default function NotFoundPage() {
  const { pathname } = useLocation()
  return (
    <PlainPage>
      <div className="space-y-2">
        <h1 className="text-[22px] font-semibold tracking-tight">Page not found</h1>
        <p className="break-words text-[14px] text-text-secondary">There's no page at {pathname}.</p>
      </div>
      <Link to="/" className={buttonVariants({ variant: "secondary", size: "lg", className: "self-start" })}>
        Go to For you
      </Link>
    </PlainPage>
  )
}
