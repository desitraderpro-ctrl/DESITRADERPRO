#property strict
#property version "1.006"
#property description "DESITRADERPRO EA authenticated multi-symbol data collector"
#property description "Support: desitraderpro@gmail.com"

// Provisioned collector presets always keep demo execution disabled. Market data
// can be read from demo or live accounts; live ORDER requests are always rejected.
input long ExpectedLogin=0;
input string ExpectedServer="";
input string AccountId="";
input string SessionId="";
input string BridgeToken="";
input uint BridgePort=0;
input bool UseFileSandbox=false;
input string BridgeDirectory="";
input string SymbolsCsv="";
input bool PermitDemoExecution=false;
input double MaximumLots=0.10;
input uint MaximumPositions=2;
input uint MaximumSpreadPoints=30;
input uint MaximumQuoteAgeMs=500;
input ulong MagicNumber=410001;

int connection=INVALID_HANDLE;
int eventFile=INVALID_HANDLE;
uint eventSegment=0;
bool fileConnected=false;
bool fileOverflowed=false;
ulong sequence=0;
string incoming="";
string seen[];
uint dropped=0;
ulong reconnectAfter=0;
uint backoffMs=1000;
string journal="";
string subscriptions[];
long lastTimes[];
uint lastOrdinals[];
int nextSymbol=0;
bool bookSubscriptions[];
bool bookPending[];
int nextBookSymbol=0;
ulong bookSequence=0;
int bookErrors[];
bool bridgeAcknowledged=false;
bool collectorStopped=false;
// Capture each delivered chart tick before any timer, disk or socket work.
// The queue is bounded; overflow is explicit rather than invented data.
MqlTick chartTicks[2048];
long chartReceipts[2048];
int chartHead=0,chartCount=0;
bool chartTickSeen=false;

string QuoteSession(string symbol)
{
 MqlDateTime clock;TimeToStruct(TimeTradeServer(),clock);
 int second=clock.hour*3600+clock.min*60+clock.sec;
 bool known=false;
 for(int day=0;day<7;day++)
 for(uint index=0;index<20;index++)
 {
  datetime start,end;
  if(!SymbolInfoSessionQuote(symbol,(ENUM_DAY_OF_WEEK)day,index,start,end)) break;
  known=true;
  int a=(int)((long)start%86400),b=(int)((long)end%86400);
  if(day==clock.day_of_week && (a==b || (a<b && second>=a && second<b) || (a>b && second>=a))) return "OPEN";
  if(day==(clock.day_of_week+6)%7 && a>b && second<b) return "OPEN";
 }
 return known ? "CLOSED" : "UNKNOWN";
}

void SendState()
{
 for(int i=0;i<ArraySize(subscriptions);i++)
  SendLine("STATE|"+BridgeToken+"|"+AccountId+"|"+SessionId+"|"+subscriptions[i]+"|"+
   IntegerToString(TerminalInfoInteger(TERMINAL_CONNECTED) ? 1 : 0)+"|1|"+
   IntegerToString(SymbolInfoInteger(subscriptions[i],SYMBOL_SELECT) ? 1 : 0)+"|"+
   IntegerToString(bookSubscriptions[i] ? 1 : 0)+"|"+QuoteSession(subscriptions[i]));
}

bool SendTick(string symbol,const MqlTick &tick,string kind,long received,uint ordinal)
{
 int digits=(int)SymbolInfoInteger(symbol,SYMBOL_DIGITS);
 sequence++;
 return SendLine(kind+"|"+BridgeToken+"|"+AccountId+"|"+SessionId+"|"+symbol+"|"+
  IntegerToString((long)sequence)+"|"+IntegerToString(tick.time_msc)+"|"+
  DoubleToString(tick.bid,digits)+"|"+DoubleToString(tick.ask,digits)+"|"+
  DoubleToString(tick.last,digits)+"|"+DoubleToString(tick.volume_real,8)+"|"+
  IntegerToString((long)tick.flags)+"|"+IntegerToString((long)tick.volume)+"|"+
  IntegerToString((long)tick.time)+"|"+IntegerToString(received)+"|"+IntegerToString(ordinal));
}

void OnTick()
{
 if(!IdentityValid()) return;
 bool subscribed=false;
 for(int i=0;i<ArraySize(subscriptions);i++) if(subscriptions[i]==_Symbol){subscribed=true;break;}
 if(!subscribed) return;
 MqlTick tick;if(!SymbolInfoTick(_Symbol,tick)) return;
 if(chartCount>=2048){dropped++;return;}
 int slot=(chartHead+chartCount)%2048;
 chartTicks[slot]=tick;chartReceipts[slot]=(long)TimeGMT()*1000;chartCount++;chartTickSeen=true;
}

void FlushChartTicks()
{
 int budget=256;
 while(chartCount>0 && budget>0)
 {
  MqlTick tick=chartTicks[chartHead];
  // Callback delivery can coalesce events. A callback counter is therefore NOT
  // the broker's CopyTicks ordinal. Resolve the actual observation against the
  // bounded broker history, or report unknown when identical rows are ambiguous.
  MqlTick history[];uint ordinal=0;int matches=0;
  int copied=CopyTicks(_Symbol,history,COPY_TICKS_ALL,(ulong)tick.time_msc,32);
  for(int n=0;n<copied;n++)
  {
   MqlTick candidate=history[n];
   if(candidate.time_msc>tick.time_msc) break;
   if(candidate.time_msc==tick.time_msc && candidate.bid==tick.bid && candidate.ask==tick.ask &&
      candidate.last==tick.last && candidate.volume==tick.volume &&
      candidate.volume_real==tick.volume_real && candidate.flags==tick.flags)
   {ordinal=(uint)n+1;matches++;}
  }
  if(matches!=1 || (copied>=32 && history[copied-1].time_msc==tick.time_msc)) ordinal=0;
  if(!SendTick(_Symbol,tick,"TICK2",chartReceipts[chartHead],ordinal)){dropped++;return;}
  chartHead=(chartHead+1)%2048;chartCount--;budget--;
 }
}

void SendBook(string symbol,string trigger)
{
 if(!IdentityValid() || (UseFileSandbox ? !fileConnected : connection==INVALID_HANDLE)) return;
 int index=-1;
 for(int i=0;i<ArraySize(subscriptions);i++) if(subscriptions[i]==symbol){index=i;break;}
 if(index<0) return;
 MqlBookInfo book[];
 bool available=bookSubscriptions[index] && MarketBookGet(symbol,book);
 string status=available ? (ArraySize(book)>0 ? "AVAILABLE" : "EMPTY") : "UNAVAILABLE";
 string levels="";
 int used=0,digits=(int)SymbolInfoInteger(symbol,SYMBOL_DIGITS);
 if(available)
 for(int i=0;i<ArraySize(book) && used<64;i++)
 {
  if(book[i].type!=BOOK_TYPE_BUY && book[i].type!=BOOK_TYPE_SELL) continue;
  if(book[i].price<=0) continue;
  double volume=book[i].volume_real>0 ? book[i].volume_real : (double)book[i].volume;
  if(volume<0) continue;
  if(used>0) levels+=";";
  levels+=(book[i].type==BOOK_TYPE_BUY ? "BID" : "ASK")+","+
          DoubleToString(book[i].price,digits)+","+DoubleToString(volume,8)+","+
          IntegerToString((long)book[i].type)+","+IntegerToString(book[i].volume)+","+DoubleToString(book[i].volume_real,8);
  used++;
 }
 if(ArraySize(book)>64) dropped++;
 bookSequence++;
 if(!SendLine("BOOK2|"+BridgeToken+"|"+AccountId+"|"+SessionId+"|"+symbol+"|"+
    IntegerToString((long)bookSequence)+"|"+IntegerToString((long)TimeGMT()*1000)+"|"+
    status+"|"+trigger+"|"+levels+"|"+IntegerToString(bookSubscriptions[index] ? 1 : 0)+"|"+
    IntegerToString(bookErrors[index])+"|"+IntegerToString(ArraySize(book)))) dropped++;
}

void OnBookEvent(const string &symbol)
{
 // Notification callback performs no disk/network I/O. Timer publishes actual
 // latest broker snapshots through the existing bounded local bridge.
 for(int i=0;i<ArraySize(subscriptions);i++)
  if(subscriptions[i]==symbol && i<ArraySize(bookPending)){bookPending[i]=true;break;}
}

bool IdentityValid()
{
 return ExpectedLogin>0 && AccountInfoInteger(ACCOUNT_LOGIN)==ExpectedLogin &&
        AccountInfoString(ACCOUNT_SERVER)==ExpectedServer;
}

bool SafeAtom(string value)
{
 return StringLen(value)>0 && StringFind(value,"|")<0 && StringFind(value,"\n")<0 && StringFind(value,"\r")<0;
}

bool SendLine(string line)
{
 if(UseFileSandbox)
 {
  if(eventFile==INVALID_HANDLE) return false;
  uchar bytes[];
  int count=StringToCharArray(line+"\n",bytes,0,WHOLE_ARRAY,CP_UTF8)-1;
  FileSeek(eventFile,0,SEEK_END);
  uint sent=FileWriteArray(eventFile,bytes,0,count);
  FileFlush(eventFile);
  if(sent!=(uint)count){FileClose(eventFile);eventFile=INVALID_HANDLE;fileConnected=false;return false;}
  if(FileSize(eventFile)>=1048576)
  {
   FileClose(eventFile);eventSegment++;
   // Stop explicitly if the local consumer falls 64 segments behind.
   if(eventSegment>=64 && FileIsExist(BridgeDirectory+"\\events-"+StringFormat("%06u",eventSegment-64)+".bin"))
   {eventFile=INVALID_HANDLE;fileConnected=false;fileOverflowed=true;return false;}
   eventFile=FileOpen(BridgeDirectory+"\\events-"+StringFormat("%06u",eventSegment)+".bin",FILE_READ|FILE_WRITE|FILE_BIN|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(eventFile==INVALID_HANDLE){fileConnected=false;return false;}
  }
  return true;
 }
 if(connection==INVALID_HANDLE || !SocketIsConnected(connection)) return false;
 uchar bytes[];
 int count=StringToCharArray(line+"\n",bytes,0,WHOLE_ARRAY,CP_UTF8)-1;
 int sent=SocketSend(connection,bytes,count);
 if(sent!=count){SocketClose(connection);connection=INVALID_HANDLE;return false;}
 return true;
}

void ConnectBridge()
{
 if(UseFileSandbox)
 {
  if(fileOverflowed || fileConnected || GetTickCount64()<reconnectAfter) return;
  bridgeAcknowledged=false;
  if(eventFile==INVALID_HANDLE)
   eventFile=FileOpen(BridgeDirectory+"\\events-"+StringFormat("%06u",eventSegment)+".bin",FILE_READ|FILE_WRITE|FILE_BIN|FILE_SHARE_READ|FILE_SHARE_WRITE);
  if(eventFile!=INVALID_HANDLE && SendLine("HELLO|"+BridgeToken+"|"+AccountId+"|"+SessionId+"|"+IntegerToString(ExpectedLogin)+"|"+ExpectedServer))
   fileConnected=true;
  else reconnectAfter=GetTickCount64()+1000;
  return;
 }
 if(connection!=INVALID_HANDLE && SocketIsConnected(connection)) return;
 if(GetTickCount64()<reconnectAfter) return;
 bridgeAcknowledged=false;
 if(connection!=INVALID_HANDLE) SocketClose(connection);
 connection=SocketCreate();
 if(connection!=INVALID_HANDLE && SocketConnect(connection,"127.0.0.1",BridgePort,100))
 {
  incoming="";
  if(SendLine("HELLO|"+BridgeToken+"|"+AccountId+"|"+SessionId+"|"+IntegerToString(ExpectedLogin)+"|"+ExpectedServer))
  {backoffMs=1000;return;}
  reconnectAfter=GetTickCount64()+backoffMs;
 }
 else
 {
  if(connection!=INVALID_HANDLE) SocketClose(connection);
  connection=INVALID_HANDLE;
  reconnectAfter=GetTickCount64()+backoffMs;
  backoffMs=(uint)MathMin(backoffMs*2,30000);
 }
}

bool SetSubscriptions(string csv)
{
 string existing="";
 for(int i=0;i<ArraySize(subscriptions);i++){if(i>0) existing+=",";existing+=subscriptions[i];}
 if(existing==csv && ArraySize(subscriptions)>0) return true;
 string proposed[];
 int count=csv=="" ? 0 : StringSplit(csv,',',proposed);
 if(count<0 || count>30) return false;
 for(int i=0;i<count;i++)
 {
  string symbol=proposed[i];
  if(!SafeAtom(symbol) || StringLen(symbol)>40 || StringFind(symbol,"/")>=0 ||
     StringFind(symbol,"\\")>=0 || StringFind(symbol,"=")>=0) return false;
  if(!SymbolSelect(symbol,true)) return false;
 }
 long savedTimes[];uint savedOrdinals[];
 ArrayResize(savedTimes,count);ArrayResize(savedOrdinals,count);
 for(int i=0;i<count;i++)
 {
  savedTimes[i]=0;savedOrdinals[i]=0;
  for(int j=0;j<ArraySize(subscriptions);j++)
   if(proposed[i]==subscriptions[j])
   {savedTimes[i]=lastTimes[j];savedOrdinals[i]=lastOrdinals[j];break;}
 }
 for(int i=0;i<ArraySize(subscriptions);i++)
  if(i<ArraySize(bookSubscriptions) && bookSubscriptions[i]) MarketBookRelease(subscriptions[i]);
 ArrayResize(bookSubscriptions,count);
 ArrayResize(bookErrors,count);
 ArrayResize(bookPending,count);
 ArrayInitialize(bookPending,true);
 nextBookSymbol=0;
 ArrayResize(subscriptions,count);ArrayResize(lastTimes,count);ArrayResize(lastOrdinals,count);
 for(int i=0;i<count;i++)
 {subscriptions[i]=proposed[i];lastTimes[i]=savedTimes[i];lastOrdinals[i]=savedOrdinals[i];
  ResetLastError();bookSubscriptions[i]=MarketBookAdd(proposed[i]);bookErrors[i]=bookSubscriptions[i] ? 0 : GetLastError();}
 nextSymbol=0;
 return true;
}

void CollectQuotes()
{
 if(!IdentityValid()) return;
 int symbols=ArraySize(subscriptions);
 if(symbols==0) return;
 int budget=32;
 for(int visited=0;visited<symbols && budget>0;visited++)
 {
  int i=nextSymbol%symbols;nextSymbol=(i+1)%symbols;
  string symbol=subscriptions[i];MqlTick latest;
  // The attached chart streams from the actual OnTick callback. Other selected
  // symbols use bounded CopyTicks reconciliation; never duplicate chart events.
  if(symbol==_Symbol && chartTickSeen) continue;
  if(!SymbolInfoTick(symbol,latest) || latest.time_msc<=0) continue;
  if(lastTimes[i]==0) lastTimes[i]=MathMax(1,latest.time_msc-1000);
  // CopyTicks uses an inclusive millisecond cursor. Remember the number already
  // read at that timestamp, so distinct ticks in one millisecond are preserved.
  if(lastOrdinals[i]>=4096){lastTimes[i]++;lastOrdinals[i]=0;dropped++;}
  MqlTick ticks[];
  uint wanted=(uint)MathMin(4096,lastOrdinals[i]+budget);
  int copied=CopyTicks(symbol,ticks,COPY_TICKS_ALL,(ulong)lastTimes[i],wanted);
  if(copied<=0) continue;
  uint skipped=0;
  long cursor=lastTimes[i];uint ordinal=lastOrdinals[i];
  for(int n=0;n<copied && budget>0;n++)
  {
   MqlTick t=ticks[n];
   if(t.time_msc<cursor) continue;
   if(t.time_msc==cursor && skipped<ordinal){skipped++;continue;}
   if(t.bid<=0 || t.ask<=0 || t.time_msc<=0)
   {
    dropped++;
    if(t.time_msc==lastTimes[i]) lastOrdinals[i]++;
    else {lastTimes[i]=t.time_msc;lastOrdinals[i]=1;}
    continue;
   }
   // This is broker CopyTicks data. Broker retention, backpressure and downtime
   // still prevent a zero-loss guarantee; historical bars are loaded separately.
   uint nextOrdinal=t.time_msc==lastTimes[i] ? lastOrdinals[i]+1 : 1;
   if(!SendTick(symbol,t,"COPYTICK3",(long)TimeGMT()*1000,nextOrdinal)){dropped++;return;}
   if(t.time_msc==lastTimes[i]) lastOrdinals[i]++;
   else {lastTimes[i]=t.time_msc;lastOrdinals[i]=1;}
   budget--;
  }
 }
}

bool Seen(string id)
{
 for(int i=0;i<ArraySize(seen);i++) if(seen[i]==id) return true;
 return false;
}

bool ReserveId(string id)
{
 if(Seen(id)) return false;
 int handle=FileOpen(journal,FILE_READ|FILE_WRITE|FILE_TXT|FILE_ANSI);
 if(handle==INVALID_HANDLE) return false;
 FileSeek(handle,0,SEEK_END);
 FileWriteString(handle,id+"\r\n");
 FileFlush(handle);FileClose(handle);
 int n=ArraySize(seen);ArrayResize(seen,n+1);seen[n]=id;
 return true;
}

void Reject(string id,string reason)
{
 SendLine("RESULT|"+BridgeToken+"|"+AccountId+"|"+SessionId+"|"+id+"|REJECTED|"+reason);
}

// Protocol: ORDER|token|account|session|id|login|server|symbol|side|volume|sl|tp|expiry_utc_ms
void HandleCommand(string line)
{
 StringReplace(line,"\r","");StringReplace(line,"\n","");
 string f[];int count=StringSplit(line,'|',f);
 if(count==5 && f[0]=="RECONNECT" && f[1]==BridgeToken && f[2]==AccountId && f[3]==SessionId && f[4]=="1")
 {bridgeAcknowledged=false;fileConnected=false;return;}
 if(count==5 && f[0]=="DETACH" && f[1]==BridgeToken && f[2]==AccountId && f[3]==SessionId && f[4]=="1")
 {
  collectorStopped=true;
  if(UseFileSandbox)
  {int done=FileOpen(BridgeDirectory+"\\detached.txt",FILE_WRITE|FILE_TXT);if(done!=INVALID_HANDLE){FileWriteString(done,"1");FileClose(done);}}
  ExpertRemove();return;
 }
 if(count==5 && f[0]=="ACK" && f[1]==BridgeToken && f[2]==AccountId && f[3]==SessionId && f[4]=="1")
 {bridgeAcknowledged=true;return;}
 if(count==5 && f[0]=="SUBSCRIBE")
 {
  if(f[1]==BridgeToken && f[2]==AccountId && f[3]==SessionId && IdentityValid())
   SetSubscriptions(f[4]);
  return;
 }
 if(count!=13 || f[0]!="ORDER") return;
 if(f[1]!=BridgeToken || f[2]!=AccountId || f[3]!=SessionId) return;
 string id=f[4];
 if(!SafeAtom(id) || StringLen(id)>64) return;
 if(!PermitDemoExecution){Reject(id,"DEMO_EXECUTION_NOT_ENABLED");return;}
 if(!IdentityValid() || StringToInteger(f[5])!=ExpectedLogin || f[6]!=ExpectedServer){Reject(id,"WRONG_ACCOUNT");return;}
 if(AccountInfoInteger(ACCOUNT_TRADE_MODE)!=ACCOUNT_TRADE_MODE_DEMO){Reject(id,"LIVE_DISABLED");return;}
 if(f[7]!=_Symbol){Reject(id,"WRONG_CHART_SYMBOL");return;}
 if(f[8]!="BUY" && f[8]!="SELL"){Reject(id,"INVALID_SIDE");return;}
 if(Seen(id)){Reject(id,"DUPLICATE_INTENT");return;}
 long now=(long)TimeGMT()*1000;
 long expiry=StringToInteger(f[12]);
 if(expiry<=now || expiry-now>5000){Reject(id,"EXPIRED");return;}
 if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) || !MQLInfoInteger(MQL_TRADE_ALLOWED) || !AccountInfoInteger(ACCOUNT_TRADE_ALLOWED)){Reject(id,"TRADING_DISABLED");return;}
 if(PositionsTotal()>=(int)MaximumPositions || PositionSelect(_Symbol)){Reject(id,"POSITION_LIMIT");return;}
 MqlTick tick;if(!SymbolInfoTick(_Symbol,tick)){Reject(id,"NO_QUOTE");return;}
 long quoteAge=(long)TimeTradeServer()*1000-tick.time_msc;
 if(quoteAge>(long)MaximumQuoteAgeMs || quoteAge < -1000){Reject(id,"STALE_QUOTE");return;}
 double point=SymbolInfoDouble(_Symbol,SYMBOL_POINT);
 if(point<=0 || (tick.ask-tick.bid)/point>MaximumSpreadPoints){Reject(id,"SPREAD_LIMIT");return;}
 double volume=StringToDouble(f[9]),sl=StringToDouble(f[10]),tp=StringToDouble(f[11]);
 double step=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_STEP);
 if(!MathIsValidNumber(volume) || !MathIsValidNumber(sl) || !MathIsValidNumber(tp) || step<=0 || volume<=0 || volume>MaximumLots || volume<SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MIN) || volume>SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MAX) || MathAbs(volume/step-MathRound(volume/step))>0.000001){Reject(id,"INVALID_VOLUME");return;}
 bool buy=f[8]=="BUY";
 double price=buy?tick.ask:tick.bid;
 double minimumStop=SymbolInfoInteger(_Symbol,SYMBOL_TRADE_STOPS_LEVEL)*point;
 if(sl<=0 || tp<=0 || (buy && (sl>=tick.bid-minimumStop || tp<=tick.ask+minimumStop)) || (!buy && (sl<=tick.ask+minimumStop || tp>=tick.bid-minimumStop))){Reject(id,"INVALID_PROTECTION");return;}
 double margin=0;
 ENUM_ORDER_TYPE side=buy?ORDER_TYPE_BUY:ORDER_TYPE_SELL;
 if(!OrderCalcMargin(side,_Symbol,volume,price,margin) || margin<=0 || margin>AccountInfoDouble(ACCOUNT_MARGIN_FREE)){Reject(id,"MARGIN_LIMIT");return;}
 // A terminal-side hard ceiling supplements, but does not replace, central portfolio risk.
 double stopProfit=0;
 if(!OrderCalcProfit(side,_Symbol,volume,price,sl,stopProfit) || MathAbs(stopProfit)>MathMin(AccountInfoDouble(ACCOUNT_EQUITY),AccountInfoDouble(ACCOUNT_BALANCE))*0.0025){Reject(id,"STOP_RISK_LIMIT");return;}
 MqlTradeRequest request={};MqlTradeCheckResult check={};MqlTradeResult result={};
 request.action=TRADE_ACTION_DEAL;request.symbol=_Symbol;request.type=side;request.volume=volume;
 request.price=price;request.sl=sl;request.tp=tp;request.magic=MagicNumber;request.deviation=10;
 request.comment=StringSubstr(id,0,30);
 int filling=(int)SymbolInfoInteger(_Symbol,SYMBOL_FILLING_MODE);
 if((filling&SYMBOL_FILLING_FOK)!=0) request.type_filling=ORDER_FILLING_FOK;
 else if((filling&SYMBOL_FILLING_IOC)!=0) request.type_filling=ORDER_FILLING_IOC;
 else {Reject(id,"UNSUPPORTED_FILLING_MODE");return;}
 if(!OrderCheck(request,check) || (check.retcode!=0 && check.retcode!=TRADE_RETCODE_DONE)){Reject(id,"ORDER_CHECK_FAILED");return;}
 // Persist BEFORE send. A crash after this point must be reconciled, never blindly retried.
 if(!ReserveId(id)){Reject(id,"JOURNAL_UNAVAILABLE_OR_DUPLICATE");return;}
 bool sent=OrderSend(request,result);
 string state="UNKNOWN";
 if(sent && (result.retcode==TRADE_RETCODE_DONE || result.retcode==TRADE_RETCODE_DONE_PARTIAL || result.retcode==TRADE_RETCODE_PLACED)) state="BROKER_ACKNOWLEDGED";
 SendLine("RESULT|"+BridgeToken+"|"+AccountId+"|"+SessionId+"|"+id+"|"+state+"|"+IntegerToString(result.retcode)+"|"+IntegerToString((long)result.order)+"|"+IntegerToString((long)result.deal)+"|"+DoubleToString(result.volume,8));
}

int OnInit()
{
 if(ExpectedLogin<=0 || !SafeAtom(ExpectedServer) || !SafeAtom(AccountId) || !SafeAtom(SessionId) || !SafeAtom(BridgeToken) || StringLen(BridgeToken)<32) return INIT_PARAMETERS_INCORRECT;
 if(!UseFileSandbox && (BridgePort<1024 || BridgePort>65535)) return INIT_PARAMETERS_INCORRECT;
 if(UseFileSandbox && (StringFind(BridgeDirectory,"DESITRADERPROEA\\")!=0 || StringFind(BridgeDirectory,"..")>=0 || StringFind(BridgeDirectory,":")>=0)) return INIT_PARAMETERS_INCORRECT;
 if(IdentityValid() && !SetSubscriptions(SymbolsCsv=="" ? _Symbol : SymbolsCsv)) return INIT_PARAMETERS_INCORRECT;
 // Journal filename is fixed to the verified numeric login; never use caller-controlled paths.
 journal="DESITRADERPRO-"+IntegerToString(ExpectedLogin)+"-intents.log";
 int handle=FileOpen(journal,FILE_READ|FILE_TXT|FILE_ANSI);
 if(handle!=INVALID_HANDLE){while(!FileIsEnding(handle)){string id=FileReadString(handle);if(StringLen(id)>0){int n=ArraySize(seen);ArrayResize(seen,n+1);seen[n]=id;}}FileClose(handle);}
 EventSetMillisecondTimer(100);if(IdentityValid()) ConnectBridge();return INIT_SUCCEEDED;
}

void OnTimer()
{
 if(!IdentityValid())
 {
  if(connection!=INVALID_HANDLE) SocketClose(connection);
  connection=INVALID_HANDLE;bridgeAcknowledged=false;fileConnected=false;return;
 }
 if(ArraySize(subscriptions)==0 && !SetSubscriptions(SymbolsCsv=="" ? _Symbol : SymbolsCsv)) return;
 ConnectBridge();if(UseFileSandbox ? !fileConnected : connection==INVALID_HANDLE) return;
 if(UseFileSandbox)
 {
  static ulong lastSubscription=0;
  if(GetTickCount64()-lastSubscription>=1000)
  {
   int acknowledgement=FileOpen(BridgeDirectory+"\\acknowledgement.txt",FILE_READ|FILE_BIN|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(acknowledgement!=INVALID_HANDLE)
   {
    if(FileSize(acknowledgement)<=1024)
    {uchar ack[];uint n=FileReadArray(acknowledgement,ack,0,(uint)FileSize(acknowledgement));if(n>0) HandleCommand(CharArrayToString(ack,0,n,CP_UTF8));}
    FileClose(acknowledgement);
   }
   int handle=FileOpen(BridgeDirectory+"\\subscriptions.txt",FILE_READ|FILE_BIN|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(handle!=INVALID_HANDLE)
   {
    if(FileSize(handle)<=16384)
    {
     uchar bytes[];uint read=FileReadArray(handle,bytes,0,(uint)FileSize(handle));
     if(read>0) HandleCommand(CharArrayToString(bytes,0,read,CP_UTF8));
    }
    FileClose(handle);
   }
   lastSubscription=GetTickCount64();
  }
 }
 else
 {
 uint available=SocketIsReadable(connection);
 if(available>0)
 {
  uchar data[];int read=SocketRead(connection,data,(uint)MathMin(available,8192),10);
  if(read>0) incoming+=CharArrayToString(data,0,read,CP_UTF8);
  int end;
  while((end=StringFind(incoming,"\n"))>=0)
  {
   if(end>16384){incoming="";SocketClose(connection);connection=INVALID_HANDLE;return;}
   string line=StringSubstr(incoming,0,end);incoming=StringSubstr(incoming,end+1);HandleCommand(line);
  }
  if(StringLen(incoming)>16384){incoming="";SocketClose(connection);connection=INVALID_HANDLE;return;}
 }
 }
 if(collectorStopped || !bridgeAcknowledged) return;
 // Report the broker clock independently of quote age. Python retains the raw
 // broker timestamp and converts to UTC before applying its freshness checks.
 static ulong lastClock=0;
 if(lastClock==0 || GetTickCount64()-lastClock>=1000)
 {
  if(!SendLine("CLOCK|"+BridgeToken+"|"+AccountId+"|"+SessionId+"|"+
     IntegerToString((long)TimeTradeServer())+"|"+IntegerToString((long)TimeGMT()))) return;
  lastClock=GetTickCount64();
 }
 static ulong lastState=0;
 if(lastState==0 || GetTickCount64()-lastState>=5000){SendState();lastState=GetTickCount64();}
 FlushChartTicks();
 CollectQuotes();
 static ulong lastBookSnapshot=0;
 if(lastBookSnapshot==0 || GetTickCount64()-lastBookSnapshot>=1000)
 {
  for(int i=0;i<ArraySize(subscriptions);i++) bookPending[i]=true;
  lastBookSnapshot=GetTickCount64();
 }
 int scanned=0,published=0,totalBooks=ArraySize(subscriptions);
 while(scanned<totalBooks && published<2)
 {
  int index=nextBookSymbol;
  nextBookSymbol=(nextBookSymbol+1)%totalBooks;scanned++;
  if(bookPending[index]){bookPending[index]=false;SendBook(subscriptions[index],"COALESCED_ACTUAL_SNAPSHOT");published++;}
 }
 static ulong last=0;
 if(GetTickCount64()-last>1000){SendLine("HEARTBEAT|"+BridgeToken+"|"+AccountId+"|"+SessionId+"|"+IntegerToString((long)sequence)+"|"+IntegerToString(dropped));last=GetTickCount64();}
}

void OnTradeTransaction(const MqlTradeTransaction &trans,const MqlTradeRequest &request,const MqlTradeResult &result)
{
 if(!IdentityValid()) return;
 SendLine("TRANSACTION|"+BridgeToken+"|"+AccountId+"|"+SessionId+"|"+IntegerToString((long)trans.type)+"|"+IntegerToString((long)trans.order)+"|"+IntegerToString((long)trans.deal)+"|"+IntegerToString((long)trans.position)+"|"+DoubleToString(trans.volume,8)+"|"+DoubleToString(trans.price,8));
}

void OnDeinit(const int reason)
{
 for(int i=0;i<ArraySize(subscriptions);i++)
  if(i<ArraySize(bookSubscriptions) && bookSubscriptions[i]) MarketBookRelease(subscriptions[i]);
 EventKillTimer();if(connection!=INVALID_HANDLE) SocketClose(connection);
 if(eventFile!=INVALID_HANDLE){FileFlush(eventFile);FileClose(eventFile);}
}
