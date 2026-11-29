# MikroTik WAN Monitor - Daily Traffic Counter Scripts & Scheduler
# Usage: upload via WinBox/FTP/SCP and run: /import mikrotik_daily_wan.rsc

:global dailyRxTotal 0
:global dailyTxTotal 0
:global lastIfRx
:global lastIfTx

:if ([:typeof $lastIfRx] != "array") do={ :set lastIfRx ({}) }
:if ([:typeof $lastIfTx] != "array") do={ :set lastIfTx ({}) }

/system script
add name=reset_daily_wan owner=admin policy=read,write,policy,test source={
    :global dailyRxTotal
    :global dailyTxTotal
    :global lastIfRx
    :global lastIfTx

    :if ([:typeof $lastIfRx] != "array") do={ :set lastIfRx ({}) }
    :if ([:typeof $lastIfTx] != "array") do={ :set lastIfTx ({}) }

    :local wanIfaces {"lte1";"lte2"}
    :foreach ifName in=$wanIfaces do={
        :if ([:len [/interface find name=$ifName]] > 0) do={
            :local curRx [/interface get [find name=$ifName] rx-byte]
            :local curTx [/interface get [find name=$ifName] tx-byte]
            :set ($lastIfRx->$ifName) $curRx
            :set ($lastIfTx->$ifName) $curTx
        }
    }

    :set dailyRxTotal 0
    :set dailyTxTotal 0
}

add name=calc_daily_wan owner=admin policy=read,write,policy,test source={
    :global dailyRxTotal
    :global dailyTxTotal
    :global lastIfRx
    :global lastIfTx

    :if (([:typeof $dailyRxTotal] = "nothing") || ([:typeof $lastIfRx] != "array")) do={
        /system script run reset_daily_wan
        :return ""
    }

    :local wanIfaces {"lte1";"lte2"}
    :foreach ifName in=$wanIfaces do={
        :if ([:len [/interface find name=$ifName]] > 0) do={
            :local curRx [/interface get [find name=$ifName] rx-byte]
            :local curTx [/interface get [find name=$ifName] tx-byte]
            :local prevRx ($lastIfRx->$ifName)
            :local prevTx ($lastIfTx->$ifName)

            :if ([:typeof $prevRx] = "nothing") do={ :set prevRx $curRx }
            :if ([:typeof $prevTx] = "nothing") do={ :set prevTx $curTx }

            :local diffRx 0
            :local diffTx 0
            :if ($curRx >= $prevRx) do={ :set diffRx ($curRx - $prevRx) } else={ :set diffRx $curRx }
            :if ($curTx >= $prevTx) do={ :set diffTx ($curTx - $prevTx) } else={ :set diffTx $curTx }

            :set dailyRxTotal ($dailyRxTotal + $diffRx)
            :set dailyTxTotal ($dailyTxTotal + $diffTx)
            :set ($lastIfRx->$ifName) $curRx
            :set ($lastIfTx->$ifName) $curTx
        }
    }
}

/system scheduler
add name=daily_wan_tick interval=1m start-time=startup on-event="/system script run calc_daily_wan" comment="Accumulate daily WAN RX/TX bytes"
add name=daily_wan_reset interval=1d start-time=00:00:00 on-event="/system script run reset_daily_wan" comment="Reset daily WAN RX/TX counters at midnight"

/system script run reset_daily_wan