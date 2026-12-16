//+------------------------------------------------------------------+
//| CalendarExport.mq5 - a SERVICE: writes MT5's economic calendar   |
//| (US / USD events) to Common\Files\calendar_usd.csv every hour,   |
//| for the trade window (trader-entry/news.py reads it).            |
//|                                                                  |
//| Install: copy to <MT5 data folder>\MQL5\Services, compile, then  |
//| Navigator > Services > CalendarExport > right-click > Start.     |
//| It runs with no chart and starts again with the terminal.        |
//| It only reads the calendar and writes one file: no trading.      |
//+------------------------------------------------------------------+
#property service
#property copyright "day-trader-skill"
#property version   "1.00"

input int YearsBack  = 2;     // history to export
input int DaysAhead  = 8;     // upcoming events to export
input int EveryMins  = 60;    // how often to rewrite the file

string Num(const MqlCalendarValue &v, const int which)
  {
   if(which == 0 && v.HasActualValue())   return DoubleToString(v.GetActualValue(), 4);
   if(which == 1 && v.HasForecastValue()) return DoubleToString(v.GetForecastValue(), 4);
   if(which == 2 && v.HasPreviousValue()) return DoubleToString(v.GetPreviousValue(), 4);
   return "";
  }

bool ExportOnce()
  {
   datetime now  = TimeTradeServer();
   datetime from = now - (datetime)YearsBack * 365 * 86400;
   datetime to   = now + (datetime)DaysAhead * 86400;
   MqlCalendarValue values[];
   if(CalendarValueHistory(values, from, to, "US", "USD") <= 0)
     {
      PrintFormat("CalendarExport: no calendar values (error %d)", GetLastError());
      return false;
     }
   int h = FileOpen("calendar_usd.tmp", FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_COMMON, ',');
   if(h == INVALID_HANDLE)
     {
      PrintFormat("CalendarExport: cannot write (error %d)", GetLastError());
      return false;
     }
   // time is the trade server's (Exness: GMT+0, so UTC); server_offset says so in seconds
   FileWrite(h, "time_server", "server_offset", "event", "importance", "actual", "forecast", "previous", "event_id");
   int offset = (int)(TimeTradeServer() - TimeGMT());
   int n = 0;
   for(int i = 0; i < ArraySize(values); i++)
     {
      MqlCalendarEvent ev;
      if(!CalendarEventById(values[i].event_id, ev))
         continue;
      if(ev.importance < CALENDAR_IMPORTANCE_MODERATE)
         continue;                                   // medium and high only
      string imp = ev.importance == CALENDAR_IMPORTANCE_HIGH ? "High" : "Medium";
      FileWrite(h, TimeToString(values[i].time, TIME_DATE | TIME_MINUTES), offset, ev.name, imp,
                Num(values[i], 0), Num(values[i], 1), Num(values[i], 2), (string)ev.id);
      n++;
     }
   FileClose(h);
   FileDelete("calendar_usd.csv", FILE_COMMON);
   if(!FileMove("calendar_usd.tmp", FILE_COMMON, "calendar_usd.csv", FILE_COMMON | FILE_REWRITE))
      PrintFormat("CalendarExport: cannot rename (error %d)", GetLastError());
   PrintFormat("CalendarExport: %d US events written", n);
   return true;
  }

void OnStart()
  {
   while(!IsStopped())
     {
      ExportOnce();
      for(int s = 0; s < EveryMins * 60 && !IsStopped(); s++)
         Sleep(1000);
     }
  }
