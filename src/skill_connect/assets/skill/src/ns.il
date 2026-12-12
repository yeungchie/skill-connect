unwindProtect(
    progn(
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
        _ReleaseRef
        _ReleaseBatch
        _NewRef
        _NewListRef
        _RefValue
        _RefFind
        _RefGet
        _ListLocationValue
        _ListIndex
        _ListStore
        _ListReplace
        _ListCommit
        _ValueKind
        _NewXfer
        _CleanXfers
        _XferCount
        _XferDropOldest
        _TableKeys
        _TableKeySame
        _TableHas
        _TableValue
        _DplExists
        _DplValue
        _DplKey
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
        _ChunkFor
        _SetChunk
        _ReleaseXfers
        _ReleaseArgs
        _CleanArgs
        _ArgCount
        _ArgDropOldest
        _ReleaseSession
        _ycSkillConnectSeq
        _ycSkillConnectInline
        _ycSkillConnectChunk
        _ycSkillConnectXferTTL
        _ycSkillConnectArgTTL
        _ycSkillConnectXferLimit
        _ycSkillConnectArgLimit
        _ycSkillConnectXfers
        _ycSkillConnectFalse
        _ycSkillConnectListStore
        _DbRefs
        _PortRefs
        _WinRefs
        _TableRefs
        _ListRefs
        _OtherRefs
        _ListXfers
        _StringXfers
        _TableXfers
        _ArgTemps
        _ycSkillConnectInlineBySession
        _ycSkillConnectChunkBySession
        _RefTableList

        ; value.il
        _Wire
        _WireSym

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
        _OpNamespaceNameOk
        _OpVarNameOk
        _OpAttrNameOk
        _OpNameAllowed
        _LogCode
        _OpNeedsName
        _OpNeedsRef
        _OpNeedsNamespace
        _OpIsList
        _OpForceValue
        _OpInlineDepth
        _PairWire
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
        Serve
        Stop
        Status
        LogDir
        LogFile
        _CiwPid
        _AbsPath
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
        _ycSkillConnectFile
    ))
)
    )
    unuseNamespace("ycSkillConnect")
)

; END

