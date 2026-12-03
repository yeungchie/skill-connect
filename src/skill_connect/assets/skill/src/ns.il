unless(findNamespace("ycSkillConnect")
    makeNamespace("ycSkillConnect")
)
addToNamespace("ycSkillConnect"
    mapcar('symbolToString '(
        ; state.il
        _Now
        _NextId
        _RefKind
        _RefTable
        _XferTable
        _TableCount
        _CleanRefs
        _ReleaseRef
        _RefCount
        _RefDropOldest
        _NewRef
        _RefFind
        _RefGet
        _ValueKind
        _NewXfer
        _CleanXfers
        _XferCount
        _XferDropOldest
        _TableKeys
        _TableHas
        _TableValue
        _DplExists
        _DplValue
        _DplHas
        _DplKeys
        _XferFind
        _DropXfer
        _XferWire
        _ListChunk
        _Utf8Continuation
        _StringChunk
        _TableChunk
        _XferNext
        _InlineFor
        _SetInline
        _ReleaseXfers
        _ReleaseArgs
        _CleanArgs
        _ArgCount
        _ArgDropOldest
        _ReleaseSession
        _ycSkillConnectSeq
        _ycSkillConnectInline
        _ycSkillConnectChunk
        _ycSkillConnectRefTTL
        _ycSkillConnectXferTTL
        _ycSkillConnectArgTTL
        _ycSkillConnectRefLimit
        _ycSkillConnectXferLimit
        _ycSkillConnectArgLimit
        _ycSkillConnectXfers
        _DbRefs
        _PortRefs
        _WinRefs
        _TableRefs
        _OtherRefs
        _ListXfers
        _StringXfers
        _TableXfers
        _ArgTemps
        _ycSkillConnectInlineBySession
        _RefTableList

        ; value.il
        _Wire
        _WireSym
        _Join

        ; arg.il
        _ToSkill
        _ToSkillList
        _ToSkillTable
        _ArgGet
        _ArgCleanup
        _ArgBegin
        _ArgChunk
        _ArgEnd
        _ycSkillConnectUsedArgs

        ; exec.il
        _Exec
        _Emit
        _SendData
        _SendErr

        ; op.il
        _Op
        _OpNameOk
        _LogCode
        _OpNeedsName
        _OpNeedsRef
        _OpNeedsNamespace
        _OpIsCompletion
        _ArgsReset
        _ArgsAppend
        _Apply
        _Field
        _ycSkillConnectObj
        _ycSkillConnectArgs
        _ycSkillConnectArgsTail
        _ycSkillConnectLogCode

        ; bootstrap.il
        Start
        Stop
        Status
        LogDir
        LogFile
        _CiwPid
        _Start
        _HandleLine
        _AfterSpaces
        _JsonBool
        _OnHello
        _SendLine
        _ycSkillConnectJob
        _ycSkillConnectHello
        _ycSkillConnectStatusId
        _ycSkillConnectStatusReply
        _ycSkillConnectScript
    ))
)

