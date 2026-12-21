import { useEffect, useRef, useState } from "react"
import { animate, useReducedMotion } from "framer-motion"

interface AnimatedNumberProps {
  value: string | number
}

// Counts up to the numeric part of `value` once per change, keeping any
// non-numeric prefix/suffix (e.g. "0%", "1,234") intact. Snaps instantly
// under prefers-reduced-motion.
export function AnimatedNumber({ value }: AnimatedNumberProps) {
  const reduceMotion = useReducedMotion()
  const [display, setDisplay] = useState(String(value))
  const prevTarget = useRef<number | null>(null)

  useEffect(() => {
    const str = String(value)
    const match = str.match(/^(\D*)([\d,]+(?:\.\d+)?)(\D*)$/)
    if (!match) {
      setDisplay(str)
      return
    }
    const [, prefix, numStr, suffix] = match
    const target = parseFloat(numStr.replace(/,/g, ""))
    if (!Number.isFinite(target)) {
      setDisplay(str)
      return
    }
    if (reduceMotion) {
      setDisplay(str)
      prevTarget.current = target
      return
    }
    const from = prevTarget.current ?? 0
    const decimals = numStr.includes(".") ? numStr.split(".")[1].length : 0
    const controls = animate(from, target, {
      duration: 0.7,
      ease: "easeOut",
      onUpdate(v) {
        const formatted = decimals > 0 ? v.toFixed(decimals) : Math.round(v).toLocaleString()
        setDisplay(`${prefix}${formatted}${suffix}`)
      },
    })
    prevTarget.current = target
    return () => controls.stop()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value, reduceMotion])

  return <>{display}</>
}
